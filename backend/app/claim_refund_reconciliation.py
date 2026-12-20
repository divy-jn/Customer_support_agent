"""Queue accepted original-method refunds in Support Tickets."""

import asyncio
from contextlib import asynccontextmanager, closing
import logging

import psycopg2

from app.claim_photos import _transaction
from app.config import settings
from app.worker_monitor import Heartbeat, poll_delay

logger = logging.getLogger(__name__)

SUBJECT = "Original-method refund reconciliation"
QUEUED_MESSAGE = "Your refund request is queued for specialist review."
PENDING_REFUND = """accepted.refund_reconciliation_ticket_id IS NULL
    AND accepted.acceptance->'option'->>'type' = 'original_payment_method'
    AND accepted.refund_reconciliation_next_attempt_at <= statement_timestamp()"""


def _queue_one(cur, claim_id: str) -> bool:
    cur.execute(
        f"""SELECT claim.customer_id, accepted.order_id
            FROM public.claim_resolution_acceptances accepted
            JOIN public.order_triage_claims claim
              ON claim.id = accepted.claim_id AND claim.order_id = accepted.order_id
            WHERE accepted.claim_id = %s AND {PENDING_REFUND}
            FOR NO KEY UPDATE OF accepted SKIP LOCKED""",
        (claim_id,),
    )
    owner = cur.fetchone()
    if owner is None:
        return False

    cur.execute(
        """INSERT INTO public.tickets (customer_id, order_id, subject, description, type, status)
           VALUES (%s, %s, %s, 'The customer confirmed a refund to their original payment method.',
                   'billing', 'escalated') RETURNING id""",
        (*owner, SUBJECT),
    )
    ticket_id, = cur.fetchone()
    cur.execute(
        """UPDATE public.claim_resolution_acceptances SET refund_reconciliation_ticket_id = %s
           WHERE claim_id = %s""",
        (ticket_id, claim_id),
    )
    return True


def run_batch(dsn: str, *, batch_size: int = 16, retry_delay: float = 30) -> int:
    """Use committed acceptances as the work source, including preexisting choices."""
    completed = 0
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("SET LOCAL statement_timeout = '10s'")
            cur.execute(
                f"""SELECT accepted.claim_id FROM public.claim_resolution_acceptances accepted
                    WHERE {PENDING_REFUND}
                    ORDER BY accepted.refund_reconciliation_next_attempt_at, accepted.claim_id LIMIT %s""",
                (batch_size,),
            )
            candidates = cur.fetchall()

        for (claim_id,) in candidates:
            try:
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    queued = _queue_one(cur, claim_id)
                completed += int(queued)
            except psycopg2.Error as exc:
                logger.warning("Refund reconciliation queue write deferred (%s).", type(exc).__name__)
                # The failed transaction rolled back both the ticket and its link.
                # Defer this candidate so other acceptances can still move through the queue.
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    cur.execute(
                        f"""UPDATE public.claim_resolution_acceptances accepted
                            SET refund_reconciliation_attempts = refund_reconciliation_attempts + 1,
                                refund_reconciliation_next_attempt_at = clock_timestamp() +
                                    make_interval(secs => LEAST(3600, %s::double precision *
                                        power(2, LEAST(refund_reconciliation_attempts, 16))))
                            WHERE accepted.claim_id = %s AND {PENDING_REFUND}""",
                        (retry_delay, claim_id),
                    )
    return completed


def add_staff_details(tickets: list[dict]) -> None:
    ticket_ids = [ticket["id"] for ticket in tickets if ticket.get("subject") == SUBJECT]
    if not ticket_ids:
        return
    with _transaction(readonly=True, unavailable="Refund reconciliation details are temporarily unavailable.") as cur:
        cur.execute(
            """SELECT ticket.id, jsonb_build_object(
                       'acceptance_id', accepted.acceptance->>'acceptance_id',
                       'claim_id', accepted.claim_id,
                       'simulated_refund_at', accepted.simulated_refund_at,
                       'payment_id', payment.id,
                       'payment_reference', accepted.payment_reference,
                       'amount_inr', accepted.amount_inr::text,
                       'line_amounts', accepted.line_amounts,
                       'items', accepted.acceptance->'items')
               FROM public.claim_resolution_acceptances accepted
               JOIN public.tickets ticket ON ticket.id = accepted.refund_reconciliation_ticket_id
               JOIN public.order_triage_claims claim
                 ON claim.id = accepted.claim_id AND claim.customer_id = ticket.customer_id
               JOIN public.payment_records payment
                 ON payment.order_id = accepted.order_id AND payment.customer_id = ticket.customer_id
               WHERE ticket.id = ANY(%s)""",
            (ticket_ids,),
        )
        details = dict(cur.fetchall())

    for ticket in tickets:
        if refund := details.get(ticket["id"]):
            settled_at = refund.pop("simulated_refund_at")
            ticket["refund_reconciliation"] = refund
            if settled_at:
                ticket["simulated_refund_at"] = settled_at
            if settings.demo_refund_simulation and refund["payment_reference"].startswith("DEMO-D"):
                ticket["demo_refund"] = True
            allocations = ", ".join(
                f"{line_id} (INR {amount})" for line_id, amount in refund["line_amounts"].items()
            )
            ticket["description"] += (
                f" Claim {refund['claim_id']}. Acceptance {refund['acceptance_id']}. "
                f"Payment record {refund['payment_id']}. Accepted INR {refund['amount_inr']}. "
                f"Order lines {allocations}."
            )


async def _poll(dsn: str, stop: asyncio.Event) -> None:
    heartbeat = Heartbeat(dsn, "refund")
    failures = 0
    while not stop.is_set():
        try:
            queued = await asyncio.to_thread(run_batch, dsn)
        except psycopg2.Error as exc:
            failures += 1
            logger.warning("Refund reconciliation batch deferred (%s).", type(exc).__name__)
        else:
            failures = 0
            await asyncio.to_thread(heartbeat.record)
            if queued:
                logger.info("Queued %d refund reconciliation tickets.", queued)
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_delay(5, failures))
        except TimeoutError:
            pass


@asynccontextmanager
async def refund_reconciliation_worker():
    if not (settings.database_dsn or settings.database_password):
        logger.warning("Refund reconciliation queue processing is unavailable without direct PostgreSQL credentials.")
        yield
        return

    dsn = (settings.database_dsn or settings.database_url_sync).replace(
        "postgresql+psycopg2://", "postgresql://", 1,
    )
    stop = asyncio.Event()
    worker = asyncio.create_task(_poll(dsn, stop))
    try:
        yield
    finally:
        stop.set()
        await worker
