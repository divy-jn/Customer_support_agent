"""Read a customer-owned claim's current resolution offer from the payment ledger."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from app.claim_assessment import _next_step
from app.claim_photo_authenticity import configured_detector_identity
from app.claim_photo_report import CURRENT_ROUTING_DECISION, REPORT_INPUTS_JOIN, report_input_parameters
from app.claim_photos import CustomerId, EVIDENCE_STEP, _claim_facts, _transaction
from app.support_policy import SUPPORT_POLICY

router = APIRouter()


class AffectedItem(BaseModel):
    line_id: int
    name: str
    quantity: int
    unit_price_inr: Decimal


class SourceRefund(BaseModel):
    type: Literal["original_payment_method"] = "original_payment_method"
    amount_inr: Decimal
    payment_method: str
    estimated_business_days: tuple[int, int]
    timing_from: Literal["approval"] = "approval"


class StoreCredit(BaseModel):
    type: Literal["optional_store_credit"] = "optional_store_credit"
    amount_inr: Decimal
    valid_calendar_months: int
    validity_from: Literal["issuance"] = "issuance"


class ResolutionOffer(BaseModel):
    status: Literal["offer_available"] = "offer_available"
    claim_id: UUID
    receipt_id: UUID
    policy_version: str = SUPPORT_POLICY["version"]
    currency: Literal["INR"] = "INR"
    items: list[AffectedItem]
    amount_inr: Decimal
    options: list[SourceRefund | StoreCredit]
    confirmation_required: bool = SUPPORT_POLICY["resolution_requires_customer_confirmation"]
    message: str = "This is a resolution offer. Your confirmation is required before it can proceed."


class ResolutionNextStep(BaseModel):
    status: Literal["awaiting_verification", "review_required", "no_offer"]
    claim_id: UUID
    policy_version: str = SUPPORT_POLICY["version"]
    next_step: Literal["await_photo_review", "specialist_review", "return_review", "warranty_review"]
    message: str


def _current_decision(cur, claim_id: UUID, customer_id: int) -> tuple[str, str | None] | None:
    try:
        detector = configured_detector_identity()
    except ValueError as exc:
        raise HTTPException(503, "Resolution offers are temporarily unavailable.") from exc
    cur.execute(
        f"""SELECT receipt.id, {CURRENT_ROUTING_DECISION}
            FROM public.order_triage_claims claim
            CROSS JOIN LATERAL (
                SELECT id, photo_count FROM public.claim_photo_receipts
                WHERE claim_id = claim.id AND evidence_step = %(step)s
                ORDER BY attempt DESC LIMIT 1
            ) receipt
            {REPORT_INPUTS_JOIN}
            WHERE claim.id = %(claim)s AND claim.customer_id = %(owner)s""",
        {**report_input_parameters(detector), "step": EVIDENCE_STEP, "claim": str(claim_id), "owner": customer_id},
    )
    return cur.fetchone()


def _quote(cur, claim_id: UUID, customer_id: int, lines: list[dict]) -> tuple[list[AffectedItem], Decimal, str] | None:
    cur.execute(
        """SELECT payment.order_id, payment.amount, payment.payment_method,
                  payment.compensation_history_complete,
                  item.id, product.name, item.quantity * item.unit_price_inr
           FROM public.order_triage_claims claim
           JOIN public.payment_records payment
             ON payment.order_id = claim.order_id AND payment.customer_id = claim.customer_id
           JOIN public.order_items item ON item.order_id = payment.order_id
           JOIN public.products product ON product.id = item.product_id
           WHERE claim.id = %s AND claim.customer_id = %s""",
        (str(claim_id), customer_id),
    )
    basket = cur.fetchall()
    if not basket:
        return None
    order_id, captured, method, history_complete, *_ = basket[0]
    if not history_complete:
        return None

    purchased = {line_id: (name, value) for _, _, _, _, line_id, name, value in basket}
    cur.execute(
        """SELECT event.state, event.amount_inr,
                  array_agg(allocation.order_item_id ORDER BY allocation.order_item_id),
                  array_agg(allocation.amount_inr ORDER BY allocation.order_item_id)
           FROM public.payment_compensation_records event
           LEFT JOIN public.payment_compensation_allocations allocation
             ON allocation.compensation_reference = event.compensation_reference
             AND allocation.order_id = event.order_id
           WHERE event.order_id = %s AND event.state IN ('settled', 'pending')
           GROUP BY event.compensation_reference""",
        (order_id,),
    )
    paid_by_line: dict[int, Decimal] = {}
    remaining_capture = captured
    for state, amount, line_ids, allocations in cur.fetchall():
        if state == "pending" or None in allocations or sum(allocations) != amount:
            return None
        remaining_capture -= amount
        for line_id, allocated in zip(line_ids, allocations, strict=True):
            paid_by_line[line_id] = paid_by_line.get(line_id, Decimal("0.00")) + allocated

    if remaining_capture < 0 or any(paid > purchased[line_id][1] for line_id, paid in paid_by_line.items()):
        return None

    items, remaining_affected = [], Decimal("0.00")
    for line in lines:
        line_id = line["line_id"]
        quantity = line["quantity"]
        unit_price = Decimal(line["unit_price_inr"])
        name, line_value = purchased[line_id]
        prior = paid_by_line.get(line_id, Decimal("0.00"))
        remaining_line = line_value - prior
        # A line allocation cannot identify which units received partial compensation.
        if prior and remaining_line and quantity != line["purchased_quantity"]:
            return None
        remaining_affected += min(quantity * unit_price, remaining_line)
        items.append(AffectedItem(line_id=line_id, name=name, quantity=quantity, unit_price_inr=unit_price))

    return items, min(remaining_affected, remaining_capture), method


@router.get("/claims/{claim_id}/resolution-offer")
def get_resolution_offer(claim_id: UUID, response: Response, customer_id: CustomerId) -> ResolutionOffer | ResolutionNextStep:
    response.headers["Cache-Control"] = "private, no-store"

    def review(message: str, *, next_step="specialist_review") -> ResolutionNextStep:
        return ResolutionNextStep(status="review_required", claim_id=claim_id, next_step=next_step, message=message)

    with _transaction(readonly=True, unavailable="Resolution offers are temporarily unavailable.") as cur:
        facts = _claim_facts(cur, customer_id, str(claim_id))
        next_step, message = _next_step(facts, datetime.now(timezone.utc))
        if next_step != EVIDENCE_STEP:
            return review(message, next_step=next_step)

        decision = _current_decision(cur, claim_id, customer_id)
        if decision is None or decision[1] is None:
            return ResolutionNextStep(
                status="awaiting_verification", claim_id=claim_id, next_step="await_photo_review",
                message="Check the latest photo submission in Order help before reviewing resolution options.",
            )
        receipt_id, verification_status = decision
        if verification_status != "VERIFIED":
            return review("A specialist needs to review the photos and confirm which resolution options apply.")

        lines = facts["lines"]
        if any(line["accessory"] is not None for line in lines):
            return review("Ask a specialist to check the missing accessory and the available resolution options.")
        if facts["issue"] not in SUPPORT_POLICY["automatic_monetary_offer_claim_types"]:
            return review("Ask a specialist to assess the affected items and confirm the available resolution options.")
        if len({line["line_id"] for line in lines}) != len(lines):
            return review("A specialist needs to verify the affected items and quantities.")

        quote = _quote(cur, claim_id, customer_id, lines)
        if quote is None:
            return review("A specialist needs to verify any prior refunds or credits and the remaining amount.")
        items, amount, method = quote
        if amount == 0:
            return ResolutionNextStep(
                status="no_offer", claim_id=claim_id, next_step="specialist_review",
                message="There is no remaining compensation for the affected items. Contact support if you have questions.",
            )

    options: list[SourceRefund | StoreCredit] = []
    destinations = SUPPORT_POLICY["refund_destinations"]
    timing = SUPPORT_POLICY["refund_business_days"].get(method)
    if timing is None:
        return review("Ask a payment specialist to check the recorded payment method and resolution options.")
    if "original_payment_method" in destinations:
        options.append(SourceRefund(amount_inr=amount, payment_method=method, estimated_business_days=tuple(timing)))
    if "optional_store_credit" in destinations:
        options.append(StoreCredit(amount_inr=amount, valid_calendar_months=SUPPORT_POLICY["credit_calendar_months"]))
    if not options:
        return review("Ask a payment specialist to check the available resolution options for this order.")

    return ResolutionOffer(claim_id=claim_id, receipt_id=receipt_id, items=items, amount_inr=amount, options=options)
