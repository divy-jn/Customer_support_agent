"""Issue accepted claim store credit through the payment ledger."""

import logging
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, NamedTuple
from uuid import UUID

import psycopg2
from dateutil.relativedelta import relativedelta
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from app.claim_photos import CustomerId, _transaction
from app.claim_resolution_offer import ResolutionAcceptance, UNAVAILABLE

router = APIRouter()
logger = logging.getLogger(__name__)


class CreditIssued(BaseModel):
    status: Literal["credit_issued"] = "credit_issued"
    claim_id: UUID
    acceptance_id: UUID
    credit_reference: str
    currency: Literal["INR"] = "INR"
    amount_inr: Decimal
    issued_at: datetime
    expires_at: datetime
    message: str = "Your store credit has been issued."


class ChoiceRecorded(BaseModel):
    status: Literal["credit_choice_recorded", "refund_choice_recorded"]
    acceptance: ResolutionAcceptance


class BatchResult(NamedTuple):
    completed: int
    failed: int


def _issued(cur, claim_id: str, customer_id: int) -> CreditIssued | None:
    cur.execute(
        """SELECT credit.claim_id, credit.acceptance_id, credit.credit_reference,
                  credit.currency, credit.amount_inr, credit.issued_at, credit.expires_at
           FROM public.customer_credits credit
           WHERE credit.claim_id = %s AND credit.customer_id = %s""",
        (claim_id, customer_id),
    )
    row = cur.fetchone()
    return CreditIssued(
        claim_id=row[0], acceptance_id=row[1], credit_reference=row[2],
        currency=row[3], amount_inr=row[4],
        issued_at=row[5].astimezone(timezone.utc), expires_at=row[6].astimezone(timezone.utc),
    ) if row else None


@router.get("/claims/{claim_id}/resolution-credit")
def get_resolution_credit(
    claim_id: UUID, response: Response, customer_id: CustomerId,
) -> CreditIssued | ChoiceRecorded:
    response.headers["Cache-Control"] = "private, no-store"
    with _transaction(readonly=True, unavailable=UNAVAILABLE) as cur:
        cur.execute(
            """SELECT accepted.acceptance FROM public.claim_resolution_acceptances accepted
               JOIN public.order_triage_claims claim ON claim.id = accepted.claim_id
               WHERE claim.id = %s AND claim.customer_id = %s""",
            (str(claim_id), customer_id),
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "This accepted resolution is unavailable.")
        acceptance = ResolutionAcceptance.model_validate(row[0])
        if issued := _issued(cur, str(claim_id), customer_id):
            return issued
        return ChoiceRecorded(
            status="credit_choice_recorded" if acceptance.option.type == "optional_store_credit"
            else "refund_choice_recorded",
            acceptance=acceptance,
        )


def _issue(cur, claim_id: str, *, issued_at: datetime | None = None) -> bool:
    # Lock in the same order as confirmation, then re-read the acceptance.
    cur.execute(
        """SELECT order_id FROM public.claim_resolution_acceptances WHERE claim_id = %s""",
        (claim_id,),
    )
    row = cur.fetchone()
    if row is None:
        return False
    order_id, = row
    cur.execute("SELECT id FROM public.orders WHERE id = %s FOR UPDATE", (order_id,))
    cur.execute("SELECT id FROM public.payment_records WHERE order_id = %s FOR NO KEY UPDATE", (order_id,))
    cur.execute(
        """SELECT accepted.order_id, accepted.amount_inr, accepted.line_amounts, accepted.acceptance,
                  accepted.issued_credit_reference, claim.customer_id
           FROM public.claim_resolution_acceptances accepted
           JOIN public.order_triage_claims claim ON claim.id = accepted.claim_id
           WHERE accepted.claim_id = %s AND accepted.credit_next_attempt_at <= statement_timestamp()
           FOR NO KEY UPDATE OF accepted SKIP LOCKED""",
        (claim_id,),
    )
    row = cur.fetchone()
    if row is None:
        return False
    order_id, amount, line_amounts, payload, issued_reference, customer_id = row
    acceptance = ResolutionAcceptance.model_validate(payload)
    if issued_reference or acceptance.option.type != "optional_store_credit":
        return False
    if acceptance.amount_inr != amount or acceptance.option.amount_inr != amount or acceptance.currency != "INR":
        raise ValueError("Accepted credit terms do not match the reserved amount.")
    allocations = {int(line_id): Decimal(value) for line_id, value in line_amounts.items()}
    if not allocations or any(value <= 0 for value in allocations.values()) or sum(allocations.values()) != amount:
        raise ValueError("Accepted line allocations do not match the reserved amount.")
    months = acceptance.option.valid_calendar_months
    cur.execute("SELECT COALESCE(%s::timestamptz, clock_timestamp())", (issued_at,))
    issued_at = cur.fetchone()[0]
    expires_at = issued_at + relativedelta(months=months)
    reference = f"store-credit:{acceptance.acceptance_id}"

    cur.execute(
        """INSERT INTO public.payment_compensation_records
               (compensation_reference, order_id, kind, state, amount_inr)
           VALUES (%s, %s, 'store_credit', 'settled', %s)""",
        (reference, order_id, amount),
    )
    cur.executemany(
        """INSERT INTO public.payment_compensation_allocations
               (compensation_reference, order_id, order_item_id, amount_inr)
           VALUES (%s, %s, %s, %s)""",
        [(reference, order_id, line_id, allocated) for line_id, allocated in allocations.items()],
    )
    cur.execute(
        """INSERT INTO public.customer_credits
               (credit_reference, acceptance_id, claim_id, customer_id, currency, amount_inr, issued_at, expires_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (reference, str(acceptance.acceptance_id), claim_id, customer_id,
         acceptance.currency, amount, issued_at, expires_at),
    )
    cur.execute(
        """UPDATE public.claim_resolution_acceptances
           SET issued_credit_reference = %s WHERE claim_id = %s""",
        (reference, claim_id),
    )
    return True


def run_batch(dsn: str, *, batch_size: int = 16, retry_delay: float = 2) -> BatchResult:
    """Process committed credit choices. Every claim uses its own transaction."""
    completed = failed = 0
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '10s'")
        cur.execute(
            """SELECT claim_id FROM public.claim_resolution_acceptances
               WHERE issued_credit_reference IS NULL
                 AND credit_next_attempt_at <= clock_timestamp()
                 AND acceptance->'option'->>'type' = 'optional_store_credit'
               ORDER BY credit_next_attempt_at, claim_id LIMIT %s""",
            (batch_size,),
        )
        candidates = [str(row[0]) for row in cur.fetchall()]
        conn.rollback()
        for claim_id in candidates:
            try:
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    issued = _issue(cur, claim_id)
                completed += issued
            except (psycopg2.Error, ValueError) as exc:
                failed += 1
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    cur.execute(
                        """UPDATE public.claim_resolution_acceptances
                           SET credit_issue_attempts = credit_issue_attempts + 1,
                               credit_next_attempt_at = clock_timestamp() +
                                   make_interval(secs => LEAST(3600, %s::double precision *
                                       power(2, LEAST(credit_issue_attempts, 16))))
                           WHERE claim_id = %s AND issued_credit_reference IS NULL
                             AND credit_next_attempt_at <= statement_timestamp()""",
                        (retry_delay, claim_id),
                    )
                logger.warning("Store credit issuance deferred for claim %s (%s)", claim_id, type(exc).__name__)
    return BatchResult(completed, failed)
