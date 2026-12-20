"""Route completed evidence to the existing Support Tickets handoff queue."""

from contextlib import closing
import logging
from typing import NamedTuple
from uuid import UUID, uuid4

import psycopg2

from app.claim_photo_authenticity import DetectorIdentity
from app.claim_photo_report import (
    CURRENT_ROUTING_DECISION,
    REPORT_INPUTS_COLUMNS,
    REPORT_INPUTS_DIGEST,
    REPORT_INPUTS_JOIN,
    REVIEW_TICKET_LINK,
    SESSION_TICKET_LINK,
    build_receipt_report,
    report_input_parameters,
)

logger = logging.getLogger(__name__)


# The claim's unique attempt sequence defines its current receipt. Check it again after locking.
READY_RECEIPTS = f"""FROM public.claim_photo_receipts receipt
    JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
    JOIN public.conversations chat ON chat.id = claim.conversation_id AND chat.customer_id = claim.customer_id
    JOIN public.claim_photo_vision_checks vision
      ON vision.receipt_id = receipt.id AND vision.analysis_version = %(vision)s AND vision.status = 'complete'
    {REPORT_INPUTS_JOIN}
    WHERE claim.completed_at IS NOT NULL
      AND (receipt.routing_next_attempt_at IS NULL OR receipt.routing_next_attempt_at <= statement_timestamp())
      AND NOT EXISTS (
          SELECT 1 FROM public.claim_photo_receipts newer
          WHERE newer.claim_id = receipt.claim_id AND newer.evidence_step = receipt.evidence_step
            AND newer.attempt > receipt.attempt
      )
      AND receipt.photo_count = (
          SELECT count(*) FROM public.claim_photo_objects photo
          JOIN public.claim_photo_analyses fingerprint ON fingerprint.object_key = photo.object_key
            AND fingerprint.analysis_version = %(fingerprint)s AND fingerprint.status = 'complete'
          JOIN public.claim_photo_authenticity_checks authenticity ON authenticity.object_key = photo.object_key
            AND authenticity.detector = %(detector)s AND authenticity.detector_version = %(detector_version)s
            AND authenticity.status = 'complete'
          WHERE photo.receipt_id = receipt.id
      )
      AND NOT EXISTS {CURRENT_ROUTING_DECISION}
"""

EXPLICIT_HANDOFF_LINK = """EXISTS (
    SELECT 1 FROM public.pending_handoffs h
    WHERE h.customer_id = claim.customer_id AND h.session_id = chat.session_id
      AND h.ticket_id = ticket.id AND h.completed_at IS NULL AND h.payload->>'claim_id' = claim.id::text
)"""


class BatchResult(NamedTuple):
    completed: int
    failed: int


def _queue_handoff(cur, claim_id, customer_id: int, order_id: int, session_id: str) -> int:
    cur.execute(
        f"""SELECT ticket.id, {REVIEW_TICKET_LINK} AS routed, {EXPLICIT_HANDOFF_LINK} AS claim_linked,
                   EXISTS (
                       SELECT 1 FROM public.pending_handoffs h
                       WHERE h.customer_id = claim.customer_id AND h.session_id = chat.session_id
                         AND h.ticket_id = ticket.id AND h.completed_at IS NULL
                         AND COALESCE(h.payload->>'claim_id', claim.id::text) = claim.id::text
                   ) OR EXISTS (
                       SELECT 1 FROM public.session_escalation_state state
                       JOIN LATERAL (
                           SELECT event.ticket_id FROM public.escalation_events event
                           WHERE event.session_id = chat.session_id AND event.customer_id = claim.customer_id
                             AND event.new_status = 'ACTIVE'
                           ORDER BY event.created_at DESC, event.escalation_event_id DESC LIMIT 1
                       ) active ON active.ticket_id = ticket.id
                       WHERE state.session_id = chat.session_id AND state.customer_id = claim.customer_id
                         AND state.status = 'ACTIVE'
                   ) AS handoff_open
            FROM public.order_triage_claims claim
            JOIN public.conversations chat ON chat.id = claim.conversation_id AND chat.customer_id = claim.customer_id
            JOIN public.tickets ticket ON ticket.customer_id = claim.customer_id
              AND (ticket.order_id = claim.order_id OR ticket.order_id IS NULL)
            WHERE claim.id = %s AND ticket.status IN ('open', 'in_progress', 'pending_customer', 'escalated')
              AND ({REVIEW_TICKET_LINK} OR {EXPLICIT_HANDOFF_LINK} OR {SESSION_TICKET_LINK})
              AND NOT EXISTS (
                  SELECT 1 FROM public.claim_photo_review_routes route
                  JOIN public.claim_photo_receipts routed ON routed.id = route.receipt_id
                  WHERE route.ticket_id = ticket.id AND routed.claim_id <> claim.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM public.pending_handoffs h
                  WHERE h.customer_id = claim.customer_id AND h.session_id = chat.session_id
                    AND h.ticket_id = ticket.id AND h.payload->>'claim_id' <> claim.id::text
              )
            ORDER BY ticket.id FOR NO KEY UPDATE OF ticket""",
        (claim_id,),
    )
    candidates = cur.fetchall()
    routed_handoffs = [candidate for candidate in candidates if candidate[1] and candidate[3]]
    explicit_handoffs = [candidate for candidate in candidates if candidate[2] and candidate[3]]
    eligible = routed_handoffs or explicit_handoffs or candidates
    if len(eligible) != 1:
        cur.execute(
            """INSERT INTO public.tickets
                    (customer_id, order_id, subject, description, status, channel)
               VALUES (%s, %s, 'Claim photo review requested', 'The customer submitted claim photos for specialist review.',
                       'escalated', 'chat') RETURNING id""",
            (customer_id, order_id),
        )
        ticket_id, = cur.fetchone()
    else:
        (ticket_id, _, _, handoff_open), = eligible
        if handoff_open:
            return ticket_id
        cur.execute(
            """UPDATE public.tickets SET status = 'escalated', updated_at = clock_timestamp()
               WHERE id = %s AND assigned_agent IS NULL AND status <> 'in_progress'""",
            (ticket_id,),
        )

    # Queue the request without an ACTIVE escalation transition. An agent takes over through
    # the existing path. The generic ticket text and queue payload contain no report findings.
    cur.execute(
        """INSERT INTO public.pending_handoffs
                (customer_id, client_request_id, session_id, ticket_id, handoff_request_id, payload)
           VALUES (%s, %s, %s, %s, %s, jsonb_build_object('claim_id', %s::text))""",
        (customer_id, str(uuid4()), session_id, ticket_id, str(uuid4()), claim_id),
    )
    return ticket_id


def _route_claim(cur, claim_id: str, detector: DetectorIdentity, parameters: dict, *, receipt_id: str) -> bool:
    # Same lock as upload attempt allocation. A fresh READ COMMITTED statement observes
    # any upload that won the lock first. Keep it through report, ticket and queue commit.
    cur.execute(
        "SELECT id FROM public.order_triage_claims WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED",
        (claim_id,),
    )
    if cur.fetchone() is None:
        return False
    cur.execute(
        f"""SELECT receipt.id, receipt.photo_count, claim.selected_lines, claim.customer_id,
                   claim.order_id, chat.session_id, {REPORT_INPUTS_DIGEST}, {REPORT_INPUTS_COLUMNS}
            {READY_RECEIPTS}
            AND claim.id = %(claim)s AND receipt.id = %(receipt)s
            FOR NO KEY UPDATE OF receipt""",
        {**parameters, "claim": claim_id, "receipt": receipt_id},
    )
    row = cur.fetchone()
    if row is None:
        return False
    receipt_id, photo_count, selected_lines, customer_id, order_id, session_id, inputs_digest, *sources = row
    report = build_receipt_report(cur, UUID(receipt_id), photo_count, selected_lines, detector, sources=tuple(sources))
    if not report.checks_complete:
        return False
    ticket_id = None
    if report.verification_status in ("NEEDS_REVIEW", "FLAGGED"):
        ticket_id = _queue_handoff(cur, claim_id, customer_id, order_id, session_id)
    match_count = sum(match["match_count"] for match in report.duplicate_matches)
    cur.execute(
        """INSERT INTO public.claim_photo_review_routes AS previous
               (receipt_id, report_version, ticket_id, review_requested_at, match_count)
           VALUES (%s, %s, %s, CASE WHEN %s::bigint IS NOT NULL THEN clock_timestamp() END, %s)
           ON CONFLICT (receipt_id, report_version) DO UPDATE
           SET ticket_id = COALESCE(EXCLUDED.ticket_id, previous.ticket_id),
               review_requested_at = COALESCE(previous.review_requested_at, EXCLUDED.review_requested_at),
               match_count = EXCLUDED.match_count""",
        (receipt_id, report.report_version, ticket_id, ticket_id, match_count),
    )
    cur.execute(
        """INSERT INTO public.claim_photo_routing_decisions
               (receipt_id, report_version, inputs_digest, verification_status)
           VALUES (%s, %s, %s, %s)""",
        (receipt_id, report.report_version, inputs_digest, report.verification_status),
    )
    cur.execute(
        """UPDATE public.claim_photo_receipts SET routing_attempts = 0, routing_next_attempt_at = NULL
           WHERE id = %s AND routing_attempts > 0""",
        (receipt_id,),
    )
    return True


def run_batch(dsn: str, detector: DetectorIdentity, *, batch_size: int, retry_delay: float = 2) -> BatchResult:
    parameters = report_input_parameters(detector)
    completed = failed = 0
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
        with conn:
            conn.set_session(isolation_level="READ COMMITTED")
            cur.execute("SET LOCAL statement_timeout = '10s'")
            cur.execute(
                f"""SELECT claim.id, receipt.id, receipt.routing_attempts, {REPORT_INPUTS_DIGEST} {READY_RECEIPTS}
                    ORDER BY receipt.received_at, receipt.id LIMIT %(limit)s""",
                {**parameters, "limit": batch_size},
            )
            candidates = cur.fetchall()
        for claim_id, receipt_id, attempts, digest in candidates:
            try:
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    routed = _route_claim(cur, claim_id, detector, parameters, receipt_id=receipt_id)
            except (psycopg2.Error, ValueError) as exc:
                # The failed transaction rolled back the ticket and handoff together.
                # Only defer this receipt if a peer hasn't routed or deferred it since selection.
                with conn:
                    cur.execute("SET LOCAL statement_timeout = '10s'")
                    cur.execute(
                        """UPDATE public.claim_photo_receipts
                           SET routing_attempts = routing_attempts + 1,
                               routing_next_attempt_at = clock_timestamp() +
                                   make_interval(secs => LEAST(3600, %s::double precision *
                                       power(2, LEAST(routing_attempts, 16))))
                           WHERE id = %s AND routing_attempts = %s
                             AND NOT EXISTS (
                                 SELECT 1 FROM public.claim_photo_routing_decisions
                                 WHERE receipt_id = %s AND report_version = %s AND inputs_digest = %s
                             )""",
                        (retry_delay, receipt_id, attempts, receipt_id, parameters["report"], digest),
                    )
                logger.warning("Claim photo handoff deferred (%s).", type(exc).__name__)
                failed += 1
            else:
                completed += int(routed)
    return BatchResult(completed, failed)
