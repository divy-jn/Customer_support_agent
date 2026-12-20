"""Customer receipts and explicit specialist settlement of synthetic refunds only."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, field_validator

from app.claim_photos import CustomerId, _transaction
from app.claim_resolution_offer import PRIVATE_RESPONSE, ResolutionAcceptance, SourceRefund, _quote
from app.config import settings
from app.dependencies import verify_agent_token

router = APIRouter()
UNAVAILABLE = "Resolution history is temporarily unavailable."


class Transaction(BaseModel):
    status: Literal["choice_recorded", "refund_queued", "refund_settled", "credit_issued"]
    at: datetime
    amount_inr: Decimal
    expires_at: datetime | None = None

    @field_validator("at", "expires_at")
    @classmethod
    def utc_time(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(timezone.utc) if value is not None else None


class DemoSettlement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acceptance_id: UUID


@router.get("/claims/{claim_id}/resolution-history")
def resolution_history(claim_id: UUID, customer_id: CustomerId, response: Response) -> list[Transaction]:
    response.headers.update(PRIVATE_RESPONSE)
    with _transaction(readonly=True, unavailable=UNAVAILABLE) as cur:
        cur.execute(
            """SELECT a.acceptance, t.created_at, a.simulated_refund_at,
                      c.issued_at, c.amount_inr, c.expires_at
               FROM public.claim_resolution_acceptances a
               JOIN public.order_triage_claims claim ON claim.id = a.claim_id AND claim.order_id = a.order_id
               LEFT JOIN public.tickets t ON t.id = a.refund_reconciliation_ticket_id
                    AND t.customer_id = claim.customer_id AND t.order_id = a.order_id
               LEFT JOIN public.customer_credits c ON c.claim_id = a.claim_id AND c.customer_id = claim.customer_id
               WHERE a.claim_id = %s AND claim.customer_id = %s""", (str(claim_id), customer_id),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, "This accepted resolution is unavailable.")
    payload, queued, settled, issued, credit, expires = row
    choice = ResolutionAcceptance.model_validate(payload)
    events = [Transaction(status="choice_recorded", at=choice.accepted_at, amount_inr=choice.amount_inr)]
    if isinstance(choice.option, SourceRefund):
        if queued:
            events.append(Transaction(status="refund_queued", at=queued, amount_inr=choice.amount_inr))
        if settled:
            events.append(Transaction(status="refund_settled", at=settled, amount_inr=choice.amount_inr))
    elif issued:
        events.append(Transaction(status="credit_issued", at=issued, amount_inr=credit, expires_at=expires))
    return events


@router.post("/tickets/{ticket_id}/simulate-refund", dependencies=[Depends(verify_agent_token)])
def simulate_refund(ticket_id: int, request: DemoSettlement, response: Response) -> Transaction:
    """A retry with the same acceptance returns the original receipt. No payment API is called."""
    response.headers.update(PRIVATE_RESPONSE)
    if not settings.demo_refund_simulation:
        raise HTTPException(404, "Demo settlement is disabled.")
    with _transaction(unavailable=UNAVAILABLE) as cur:
        cur.execute("""SELECT order_id FROM public.claim_resolution_acceptances
                       WHERE refund_reconciliation_ticket_id = %s""", (ticket_id,))
        target = cur.fetchone()
        if target is None:
            raise HTTPException(404, "Refund request unavailable.")
        # Follow the confirmation and credit workers' lock order.
        cur.execute("SELECT id FROM public.orders WHERE id = %s FOR UPDATE", target)
        cur.execute("SELECT id FROM public.payment_records WHERE order_id = %s FOR NO KEY UPDATE", target)
        cur.execute(
            """SELECT a.claim_id, t.customer_id, a.acceptance, a.line_amounts, a.amount_inr,
                      a.simulated_refund_at, p.transaction_reference, p.status, t.status,
                      p.payment_method, a.issued_credit_reference
               FROM public.claim_resolution_acceptances a
               JOIN public.tickets t ON t.id = a.refund_reconciliation_ticket_id AND t.order_id = a.order_id
               JOIN public.order_triage_claims claim ON claim.id = a.claim_id
                    AND claim.customer_id = t.customer_id AND claim.order_id = a.order_id
               JOIN public.payment_records p ON p.order_id = a.order_id AND p.customer_id = t.customer_id
                    AND p.transaction_reference = a.payment_reference
               WHERE t.id = %s AND a.order_id = %s AND a.acceptance->>'acceptance_id' = %s
                    AND p.transaction_reference ~ '^DEMO-D[0-9]+$'
               FOR UPDATE OF a, t""", (ticket_id, target[0], str(request.acceptance_id)),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(409, "Refresh this ticket and verify its demo payment.")
        claim, owner, payload, lines, amount, settled, payment, status, ticket, method, credit = row
        choice = ResolutionAcceptance.model_validate(payload)
        if settled:
            return Transaction(status="refund_settled", at=settled, amount_inr=amount)
        if (not isinstance(choice.option, SourceRefund) or str(choice.claim_id) != str(claim) or credit
                or choice.amount_inr != amount or choice.option.amount_inr != amount or choice.option.payment_method != method
                or ticket not in {"open", "in_progress", "escalated"} or status != "captured"):
            raise HTTPException(409, "Review the payment, accepted terms and open ticket first.")

        # Include this reservation when checking the remaining capture and every line limit.
        quote = _quote(cur, choice.claim_id, owner, [])
        allocations = {int(key): Decimal(value) for key, value in lines.items()}
        limits = {item.line_id: item.quantity * item.unit_price_inr for item in choice.items}
        if (not quote or quote.payment_reference != payment or sum(allocations.values()) != amount
                or any(not 0 < value <= limits.get(key, 0) for key, value in allocations.items())):
            raise HTTPException(409, "The payment history or reserved amounts need review.")

        reference = f"demo-refund:{request.acceptance_id}"
        cur.execute(
            """INSERT INTO public.payment_compensation_records
                   (compensation_reference, order_id, kind, state, amount_inr)
               VALUES (%s, %s, 'source_refund', 'settled', %s)""", (reference, target[0], amount),
        )
        cur.executemany(
            """INSERT INTO public.payment_compensation_allocations
                   (compensation_reference, order_id, order_item_id, amount_inr) VALUES (%s,%s,%s,%s)""",
            [(reference, target[0], key, value) for key, value in allocations.items()],
        )
        cur.execute(
            """UPDATE public.claim_resolution_acceptances
               SET simulated_refund_reference = %s, simulated_refund_at = clock_timestamp()
               WHERE claim_id = %s RETURNING simulated_refund_at""", (reference, str(claim)),
        )
        settled = cur.fetchone()[0]
        return Transaction(status="refund_settled", at=settled, amount_inr=amount)
