"""Claim processing signals. Only aggregate counts and poll times leave this module."""

from contextlib import closing
import logging
from time import monotonic

import psycopg2

from app.claim_photo_authenticity import configured_detector_identity
from app.claim_photo_report import report_input_parameters
from app.claim_photos import _transaction
from app.config import settings

logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 30
STALE_SECONDS = 180


def poll_delay(interval: float, failures: int) -> float:
    """Back off only when a whole batch fails, retaining interruptible waits."""
    return min(60, interval * 2 ** min(failures, 11))


class Heartbeat:
    """Called by a single poller after a batch, even if it found no work."""

    def __init__(self, dsn: str, lane: str):
        self.dsn = dsn
        self.lane = lane
        self.next_write = 0.0

    def record(self) -> None:
        now = monotonic()
        if now < self.next_write:
            return
        self.next_write = now + HEARTBEAT_SECONDS
        try:
            with closing(psycopg2.connect(self.dsn, connect_timeout=2)) as conn, conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s'")
                cur.execute(
                    """INSERT INTO public.claim_worker_heartbeats (lane) VALUES (%s)
                       ON CONFLICT (lane) DO UPDATE SET polled_at = clock_timestamp()""",
                    (self.lane,),
                )
        except psycopg2.Error as exc:
            logger.warning("Could not record %s poll (%s).", self.lane, type(exc).__name__)


def snapshot() -> dict:
    with _transaction(readonly=True, unavailable="Worker status is temporarily unavailable.") as cur:
        cur.execute("SET LOCAL statement_timeout = '4s'")
        params = report_input_parameters(configured_detector_identity())
        cur.execute(
            """SELECT lane, floor(greatest(0, extract(epoch FROM now() - polled_at)))::bigint
               FROM public.claim_worker_heartbeats"""
        )
        ages = dict(cur.fetchall())
        lanes = ["fingerprint", "authenticity",
                 *(f"vision-{n + 1}" for n in range(settings.claim_photo_worker_vision_concurrency)),
                 "routing", "credit", "refund"]

        cur.execute(
            """WITH outstanding AS (
                   SELECT 'credit' AS kind, credit_next_attempt_at AS due, credit_issue_attempts AS attempts
                   FROM public.claim_resolution_acceptances
                   WHERE issued_credit_reference IS NULL AND acceptance->'option'->>'type' = 'optional_store_credit'
                   UNION ALL
                   SELECT 'refund', refund_reconciliation_next_attempt_at, refund_reconciliation_attempts
                   FROM public.claim_resolution_acceptances
                   WHERE refund_reconciliation_ticket_id IS NULL
                     AND acceptance->'option'->>'type' = 'original_payment_method'
               )
               SELECT kind, count(*), count(*) FILTER (WHERE due > now()), max(attempts),
                      floor(greatest(0, extract(epoch FROM now() - min(due))))::bigint
               FROM outstanding GROUP BY kind"""
        )
        queues = {kind: dict(pending=0, deferred=0, max_attempts=0, overdue_seconds=0)
                  for kind in ("credit", "refund")}
        for kind, pending, deferred, attempts, overdue in cur.fetchall():
            queues[kind] = dict(pending=pending, deferred=deferred, max_attempts=attempts, overdue_seconds=overdue)

        # Count current receipts awaiting their first decision or a failed re-route.
        # Never load photo bytes, model findings, or customer details for the dashboard.
        cur.execute(
            """WITH current_receipts AS (
                   SELECT DISTINCT ON (claim_id, evidence_step) id, received_at, routing_attempts
                   FROM public.claim_photo_receipts
                   ORDER BY claim_id, evidence_step, attempt DESC
               )
               SELECT count(*), count(*) FILTER (WHERE routing_attempts > 0),
                      floor(greatest(0, extract(epoch FROM now() - min(received_at))))::bigint
               FROM current_receipts receipt
               WHERE routing_attempts > 0 OR NOT EXISTS (
                   SELECT 1 FROM public.claim_photo_routing_decisions d
                   WHERE d.receipt_id = receipt.id AND d.report_version = %(report)s
               )""", params,
        )
        pending, routing_retries, oldest = cur.fetchone()
        cur.execute(
            """WITH checks AS (
                   SELECT lease_expires_at, status FROM public.claim_photo_vision_checks
                   WHERE analysis_version = %(vision)s AND status <> 'complete'
                   UNION ALL
                   SELECT lease_expires_at, status FROM public.claim_photo_authenticity_checks
                   WHERE detector = %(detector)s AND detector_version = %(detector_version)s AND status <> 'complete'
                   UNION ALL
                   SELECT NULL, status FROM public.claim_photo_analyses
                   WHERE analysis_version = %(fingerprint)s AND status = 'retryable'
               )
               SELECT count(*) FILTER (WHERE lease_expires_at <= now()),
                      count(*) FILTER (WHERE lease_expires_at > now()),
                      count(*) FILTER (WHERE status = 'retryable') FROM checks""", params,
        )
        expired, active, retries = cur.fetchone()
    return {
        "polls": [{"lane": lane, "age_seconds": ages.get(lane),
                   "state": "missing" if lane not in ages else "stale" if ages[lane] >= STALE_SECONDS else "recent"}
                  for lane in lanes],
        "queues": queues,
        "photos": dict(pending=pending, routing_retries=routing_retries, oldest_seconds=oldest,
                       expired_leases=expired, active_leases=active, retryable_checks=retries),
    }
