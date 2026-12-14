"""Private staff review report for one committed photo receipt."""

import logging
from contextlib import closing, contextmanager
from datetime import datetime
from typing import Annotated, Literal, NamedTuple
from uuid import UUID

import psycopg2
from psycopg2.extras import Json
from PIL import Image
from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field, ValidationError

from app.claim_photo_authenticity import DetectorIdentity, configured_detector_identity
from app.claim_photo_export import prepare_photo_jpeg
from app.claim_photos import MAX_FILES
from app.claim_photo_verification import ANALYSIS_VERSION as FINGERPRINT_VERSION
from app.claim_photo_vision import ANALYSIS_VERSION as VISION_VERSION, VisionFindings
from app.config import settings
from app.dependencies import verify_agent_token

router = APIRouter()
logger = logging.getLogger(__name__)
REPORT_VERSION = 1
FLAGGED_THRESHOLD = 60
THUMBNAIL_EDGE = 480
THUMBNAIL_MAX_BYTES = 192 * 1024
PRIVATE_RESPONSE = {"Cache-Control": "private, no-store"}
TicketId = Annotated[int, Path(gt=0, le=2**63 - 1)]
PhotoPosition = Annotated[int, Path(ge=1, le=MAX_FILES)]
StaffAccess = Annotated[bool, Depends(verify_agent_token)]


class Rule(NamedTuple):
    points: int
    reason: str


RULES = {
    "product_conflict": Rule(60, "A photo shows a conflicting product or model. Check the label against the selected line."),
    "issue_conflict": Rule(60, "A photo shows a visible conflict with the reported issue. Review the cited evidence."),
    "invoice_conflict": Rule(60, "A readable document or label conflicts with the owned order. Check the cited reference."),
    "cross_order_exact": Rule(60, "Exact original bytes also appear on another order. Check whether reuse is explainable."),
    "cross_order_similar": Rule(20, "A visually similar photo appears on another order. Similarity alone is uncertain."),
    "same_order_exact": Rule(10, "Exact original bytes appear on another claim for this order."),
    "same_order_similar": Rule(5, "A similar photo appears on another claim for this order."),
    "same_claim_repeat": Rule(0, "This claim contains repeated or visually similar evidence."),
    "capture_before_delivery": Rule(15, "Comparable metadata places capture before delivery. Confirm the timestamp and context."),
    "ai_generation_signal": Rule(15, "The configured detector reported a possible generation signal. Review its limitations."),
    "digital_editing_signal": Rule(5, "The configured detector reported a possible editing signal. Review its limitations."),
    "checks_incomplete": Rule(0, "One or more configured checks are pending, missing, or retryable."),
    "product_unconfirmed": Rule(0, "Confirm the product or model on the selected order line."),
    "issue_unconfirmed": Rule(0, "Establish the reported issue on the selected items, including any claimed accessory."),
}
VISION_CONFLICTS = {
    "product_model": "product_conflict",
    "reported_issue": "issue_conflict",
    "invoice_label": "invoice_conflict",
}
DUPLICATE_RULES = {
    ("different_order", "exact_reuse"): "cross_order_exact",
    ("different_order", "visual_similarity"): "cross_order_similar",
    ("different_claim_same_order", "exact_reuse"): "same_order_exact",
    ("different_claim_same_order", "visual_similarity"): "same_order_similar",
    ("same_claim", "exact_reuse"): "same_claim_repeat",
    ("same_claim", "visual_similarity"): "same_claim_repeat",
}


class ReportFlag(BaseModel):
    code: str
    points: int
    photo_positions: list[int]
    reason: str


class ClaimPhotoReport(BaseModel):
    receipt_id: UUID
    report_version: int
    verification_status: Literal["VERIFIED", "NEEDS_REVIEW", "FLAGGED"]
    risk_score: int = Field(ge=0, le=100)
    checks_complete: bool
    flags: list[ReportFlag]
    authenticity_summary: str
    source_versions: dict
    photos: list[dict]
    vision_findings: VisionFindings | None
    duplicate_matches: list[dict]


SESSION_TICKET_LINK = """(
    (chat.ticket_id = ticket.id
     OR EXISTS (SELECT 1 FROM public.pending_handoffs h
                WHERE h.customer_id = claim.customer_id
                  AND h.session_id = chat.session_id AND h.ticket_id = ticket.id)
     OR EXISTS (SELECT 1 FROM public.escalation_events e
                WHERE e.customer_id = claim.customer_id
                  AND e.session_id = chat.session_id AND e.ticket_id = ticket.id))
    AND NOT EXISTS (
        SELECT 1 FROM public.order_triage_claims other
        WHERE other.conversation_id = chat.id AND other.id <> claim.id
          AND other.customer_id = claim.customer_id AND other.completed_at IS NOT NULL
          AND (ticket.order_id IS NULL OR other.order_id = ticket.order_id)
    )
)"""

ROUTED_TICKETS = """
    SELECT 1 FROM public.claim_photo_review_routes route
    JOIN public.claim_photo_receipts routed ON routed.id = route.receipt_id
    WHERE routed.claim_id = claim.id AND route.ticket_id IS NOT NULL
"""
REVIEW_TICKET_LINK = f"EXISTS ({ROUTED_TICKETS} AND route.ticket_id = ticket.id)"

LINKED_RECEIPTS = f"""FROM public.claim_photo_receipts receipt
           JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
           JOIN public.conversations chat ON chat.id = claim.conversation_id
           JOIN public.tickets ticket ON ticket.id = %s AND ticket.customer_id = claim.customer_id
           WHERE chat.customer_id = claim.customer_id
             AND claim.completed_at IS NOT NULL
             AND (ticket.order_id IS NULL OR ticket.order_id = claim.order_id)
             AND ({REVIEW_TICKET_LINK} OR (NOT EXISTS ({ROUTED_TICKETS}) AND {SESSION_TICKET_LINK}))
"""


@contextmanager
def _report_cursor():
    try:
        dsn = (settings.database_dsn or settings.database_url_sync).replace("postgresql+psycopg2://", "postgresql://", 1)
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn, conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '10s'")
            yield cur
    except (psycopg2.Error, ValueError) as exc:
        logger.warning("Claim photo evidence unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "Photo evidence is temporarily unavailable.", headers=PRIVATE_RESPONSE) from exc


def _linked_receipt(cur, ticket_id: int, receipt_id: str):
    # Keep builds for this receipt in order. Read the source snapshot after taking the lock.
    cur.execute(
        f"""SELECT receipt.photo_count, claim.selected_lines {LINKED_RECEIPTS}
            AND receipt.id = %s FOR NO KEY UPDATE OF receipt""",
        (ticket_id, receipt_id),
    )
    return cur.fetchone()


REPORT_INPUTS_JOIN = """CROSS JOIN LATERAL (
           WITH photos AS (
               SELECT object_key, position FROM public.claim_photo_objects WHERE receipt_id = receipt.id
           ), photo_checks AS (
               SELECT photo.position, COALESCE(f.status, 'missing') AS fingerprint_status,
                      f.has_exif, f.delivery_relation,
                      COALESCE(a.status, 'missing') AS authenticity_status, a.findings AS authenticity_findings
               FROM photos photo
               LEFT JOIN public.claim_photo_analyses f
                   ON f.object_key = photo.object_key AND f.analysis_version = %(fingerprint)s
               LEFT JOIN public.claim_photo_authenticity_checks a ON a.object_key = photo.object_key
                   AND a.detector = %(detector)s AND a.detector_version = %(detector_version)s
           ), duplicate_matches AS (
               SELECT photo.position, match.kind, match.scope, count(*) AS match_count,
                      min(match.hamming_distance) AS minimum_hamming_distance
               FROM photos photo
               CROSS JOIN LATERAL (
                   SELECT kind, scope, hamming_distance FROM public.claim_photo_matches
                   WHERE analysis_version = %(fingerprint)s AND object_a = photo.object_key
                   UNION ALL
                   SELECT kind, scope, hamming_distance FROM public.claim_photo_matches
                   WHERE analysis_version = %(fingerprint)s AND object_b = photo.object_key
               ) match
               GROUP BY photo.position, match.kind, match.scope
           )
           SELECT COALESCE((SELECT jsonb_agg(p ORDER BY p.position) FROM photo_checks p), '[]') AS photos,
                  COALESCE((SELECT jsonb_agg(m ORDER BY m.position, m.scope, m.kind)
                            FROM duplicate_matches m), '[]') AS matches,
                  COALESCE(v.status, 'missing') AS vision_status, v.model_id, v.findings
           FROM (VALUES (1)) snapshot_anchor
           LEFT JOIN public.claim_photo_vision_checks v
                ON v.receipt_id = receipt.id AND v.analysis_version = %(vision)s
       ) evidence"""
REPORT_INPUTS_COLUMNS = "evidence.photos, evidence.matches, evidence.vision_status, evidence.model_id, evidence.findings"
# Use the normalized inputs of the report, including grouped matches, rather than
# report storage, which can also be refreshed independently by a staff read.
REPORT_INPUTS_DIGEST = f"""sha256(convert_to(jsonb_build_array(
    %(report)s::integer, %(fingerprint)s::integer, %(vision)s::integer,
    %(detector)s::text, %(detector_version)s::text, receipt.photo_count, claim.selected_lines,
    {REPORT_INPUTS_COLUMNS}
)::text, 'UTF8'))"""
CURRENT_ROUTING_DECISION = f"""(
    SELECT decision.verification_status FROM public.claim_photo_routing_decisions decision
    WHERE decision.receipt_id = receipt.id AND decision.report_version = %(report)s
      AND decision.inputs_digest = {REPORT_INPUTS_DIGEST}
)"""


def report_input_parameters(detector: DetectorIdentity) -> dict:
    return {"fingerprint": FINGERPRINT_VERSION, "vision": VISION_VERSION, "report": REPORT_VERSION,
            "detector": detector.detector, "detector_version": detector.version}


def _sources(cur, receipt_id: str, detector: DetectorIdentity):
    cur.execute(
        f"""SELECT {REPORT_INPUTS_COLUMNS} FROM public.claim_photo_receipts receipt
            {REPORT_INPUTS_JOIN} WHERE receipt.id = %(receipt)s""",
        {**report_input_parameters(detector), "receipt": receipt_id},
    )
    return cur.fetchone()


def _flag(code: str, positions=(), *, reason: str | None = None, points: int | None = None) -> ReportFlag:
    rule = RULES[code]
    return ReportFlag(code=code, points=rule.points if points is None else points,
                      photo_positions=sorted(set(positions)), reason=reason or rule.reason)


def _duplicate_flags(matches: list[dict]) -> list[ReportFlag]:
    positions_by_code: dict[str, list[int]] = {}
    for match in matches:
        code = DUPLICATE_RULES[match["scope"], match["kind"]]
        positions_by_code.setdefault(code, []).append(match["position"])
    ordered = sorted(positions_by_code, key=lambda code: (-RULES[code].points, code))
    return [
        _flag(code, positions_by_code[code], points=0,
              reason=RULES[code].reason + " The stronger duplicate signal already accounts for this category.")
        if index and RULES[code].points else _flag(code, positions_by_code[code])
        for index, code in enumerate(ordered)
    ]


def _summarize(status: str, flags: list[ReportFlag], vision: VisionFindings | None,
               photos: list[dict], selected_lines: list[dict], accessories: list[str]) -> str:
    if status == "VERIFIED":
        return ("The completed vision check supports the selected product/model and the reported issue. "
                "Fingerprint and authenticity checks are complete.")
    if status == "FLAGGED":
        lead = max(flags, key=lambda flag: flag.points)
        if lead.code == "cross_order_exact":
            positions = ", ".join(map(str, lead.photo_positions))
            label = "Photo" if len(lead.photo_positions) == 1 else "Photos"
            return (f"{label} {positions} of this receipt matched exactly across orders. "
                    "Check whether reuse is explainable.")
        return lead.reason

    follow_up = []
    for flag in flags:
        if flag.code == "product_unconfirmed":
            follow_up.append(flag.reason)
        elif flag.code == "issue_unconfirmed":
            if vision and vision.product_model.status == "supported":
                names = sorted({line["name"] for line in selected_lines if line.get("name")})
                product = f"the {names[0]} model" if len(names) == 1 else "the selected product/model"
                follow_up.append(f"The vision check supports {product}.")
            follow_up.append(
                f"Establish whether the order was missing the claimed {', '.join(accessories).lower()}."
                if accessories else flag.reason
            )
        elif flag.code == "checks_incomplete":
            pending = []
            if any(photo["fingerprint_status"] != "complete" for photo in photos):
                pending.append("fingerprint")
            if vision is None:
                pending.append("vision")
            if any(photo["authenticity_status"] != "complete" for photo in photos):
                pending.append("authenticity detector")
            follow_up.append(f"Complete the outstanding checks ({', '.join(pending)})." if pending
                             else "Confirm that all receipt photos are available for verification.")
    if follow_up:
        return " ".join(follow_up)
    lead = max(flags, key=lambda flag: flag.points)
    if lead.code in ("cross_order_similar", "same_order_exact", "same_order_similar"):
        return lead.reason + " Check whether the overlap is explainable."
    return lead.reason


def _build_report(receipt_id: UUID, expected_photos: int, selected_lines: list[dict],
                  detector: DetectorIdentity, sources: tuple) -> ClaimPhotoReport:
    photos, matches, vision_status, model_id, raw_vision = sources
    positions = {photo["position"] for photo in photos}
    vision = None
    if vision_status == "complete":
        try:
            vision = VisionFindings.model_validate(raw_vision, context={"photo_positions": positions})
        except ValidationError:
            vision_status = "invalid"
    incomplete_photos = {
        photo["position"] for photo in photos
        if photo["fingerprint_status"] != "complete" or photo["authenticity_status"] != "complete"
    }
    expected_positions = set(range(1, expected_photos + 1))
    checks_complete = vision is not None and positions == expected_positions and not incomplete_photos
    flags = _duplicate_flags(matches)
    if before_delivery := [photo["position"] for photo in photos if photo["delivery_relation"] == "before_delivery"]:
        flags.append(_flag("capture_before_delivery", before_delivery))
    for finding, code in (("ai_generation", "ai_generation_signal"), ("digital_editing", "digital_editing_signal")):
        signals = [
            photo["position"] for photo in photos
            if (photo["authenticity_findings"] or {}).get(finding, {}).get("status") == "signal_observed"
        ]
        if signals:
            flags.append(_flag(code, signals))
    if not checks_complete:
        flags.append(_flag("checks_incomplete", incomplete_photos | (expected_positions ^ positions)))
    accessories = sorted({line["accessory"] for line in selected_lines if line.get("accessory")})
    if vision:
        for field, code in VISION_CONFLICTS.items():
            finding = getattr(vision, field)
            if finding.status == "contradicted":
                flags.append(_flag(code, finding.photo_positions))
        if vision.product_model.status == "inconclusive":
            flags.append(_flag("product_unconfirmed", vision.product_model.photo_positions))
        if vision.reported_issue.status == "inconclusive":
            reason = f"Establish whether the claimed accessory is missing ({', '.join(accessories)})." if accessories else None
            flags.append(_flag("issue_unconfirmed", vision.reported_issue.photo_positions, reason=reason))
    score = min(100, sum(flag.points for flag in flags))
    status = "NEEDS_REVIEW"
    if score >= FLAGGED_THRESHOLD:
        status = "FLAGGED"
    elif score == 0 and checks_complete and vision and vision.product_model.status == vision.reported_issue.status == "supported":
        status = "VERIFIED"
    summary = _summarize(status, flags, vision, photos, selected_lines, accessories)
    return ClaimPhotoReport(
        receipt_id=receipt_id, report_version=REPORT_VERSION, verification_status=status, risk_score=score,
        checks_complete=checks_complete, flags=flags, authenticity_summary=summary,
        source_versions={
            "fingerprint": FINGERPRINT_VERSION,
            "duplicate_matches": FINGERPRINT_VERSION,
            "vision": {"version": VISION_VERSION, "model_id": model_id, "status": vision_status},
            "authenticity": detector.model_dump(),
        },
        photos=photos, vision_findings=vision, duplicate_matches=matches,
    )


class StaffPhotoReceipt(BaseModel):
    receipt_id: UUID
    photo_count: int
    attempt: int
    received_at: datetime


@router.get("/tickets/{ticket_id}/photo-receipts", response_model=list[StaffPhotoReceipt])
def list_staff_photo_receipts(ticket_id: TicketId, response: Response, _: StaffAccess):
    response.headers.update(PRIVATE_RESPONSE)
    with _report_cursor() as cur:
        cur.execute(
            f"""SELECT receipt.id, receipt.photo_count, receipt.attempt, receipt.received_at {LINKED_RECEIPTS}
                ORDER BY receipt.received_at DESC, receipt.attempt DESC, receipt.id DESC""",
            (ticket_id,),
        )
        return [
            StaffPhotoReceipt(receipt_id=receipt_id, photo_count=count, attempt=attempt, received_at=received_at)
            for receipt_id, count, attempt, received_at in cur
        ]


@router.get("/tickets/{ticket_id}/photo-receipts/{receipt_id}/photos/{position}/thumbnail")
def get_staff_photo_thumbnail(ticket_id: TicketId, receipt_id: UUID, position: PhotoPosition, _: StaffAccess):
    with _report_cursor() as cur:
        cur.execute(
            f"""SELECT photo.original FROM public.claim_photo_objects photo
                WHERE photo.receipt_id = %s AND photo.position = %s
                  AND EXISTS (SELECT 1 {LINKED_RECEIPTS} AND receipt.id = photo.receipt_id)""",
            (str(receipt_id), position, ticket_id),
        )
        photo = cur.fetchone()
    if photo is None:
        raise HTTPException(404, "No photo is linked to this ticket and receipt.", headers=PRIVATE_RESPONSE)
    try:
        thumbnail = prepare_photo_jpeg(bytes(photo[0]), max_edge=THUMBNAIL_EDGE, max_bytes=THUMBNAIL_MAX_BYTES)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        logger.warning("Claim photo thumbnail unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "Photo thumbnail is temporarily unavailable.", headers=PRIVATE_RESPONSE) from exc
    return Response(thumbnail, media_type="image/jpeg",
                    headers={**PRIVATE_RESPONSE, "X-Content-Type-Options": "nosniff"})


@router.get("/dashboard/sessions/{session_id}/ticket")
def get_session_evidence_ticket(session_id: str, response: Response, _: StaffAccess) -> dict[str, int | None]:
    """Find the ticket attached to the monitored conversation or its latest durable handoff."""
    response.headers.update(PRIVATE_RESPONSE)
    with _report_cursor() as cur:
        cur.execute(
            """SELECT ticket.id FROM public.conversations chat
               CROSS JOIN LATERAL (
                   SELECT chat.ticket_id, 1 AS rank, NULL::timestamptz AS linked_at
                   UNION ALL
                   SELECT h.ticket_id, 0, h.created_at FROM public.pending_handoffs h
                   WHERE h.session_id = chat.session_id AND h.customer_id = chat.customer_id
                   UNION ALL
                   SELECT e.ticket_id, 0, e.created_at FROM public.escalation_events e
                   WHERE e.session_id = chat.session_id AND e.customer_id = chat.customer_id
                   UNION ALL
                   SELECT route.ticket_id, 2, route.review_requested_at
                   FROM public.order_triage_claims claim
                   JOIN public.claim_photo_receipts receipt ON receipt.claim_id = claim.id
                   JOIN public.claim_photo_review_routes route ON route.receipt_id = receipt.id
                   JOIN public.tickets open_ticket ON open_ticket.id = route.ticket_id
                        AND open_ticket.status IN ('open', 'in_progress', 'pending_customer', 'escalated')
                   WHERE claim.conversation_id = chat.id AND claim.customer_id = chat.customer_id
               ) link
               JOIN public.tickets ticket ON ticket.id = link.ticket_id AND ticket.customer_id = chat.customer_id
               WHERE chat.session_id = %s
               ORDER BY link.rank DESC, link.linked_at DESC NULLS LAST, ticket.id DESC LIMIT 1""",
            (session_id,),
        )
        row = cur.fetchone()
    return {"ticket_id": row[0] if row else None}


@router.get("/tickets/{ticket_id}/photo-receipts/{receipt_id}/report", response_model=ClaimPhotoReport)
def get_claim_photo_report(
    receipt_id: UUID, response: Response, ticket_id: TicketId, _: StaffAccess,
) -> ClaimPhotoReport:
    """Refresh the persisted review report for a receipt linked to this staff ticket."""
    response.headers["Cache-Control"] = "no-store"
    with _report_cursor() as cur:
        linked = _linked_receipt(cur, ticket_id, str(receipt_id))
        if linked is None:
            raise HTTPException(404, "No photo receipt is linked to this ticket.")
        return build_receipt_report(cur, receipt_id, *linked, configured_detector_identity())


def build_receipt_report(
    cur, receipt_id: UUID, photo_count: int, selected_lines: list[dict], detector: DetectorIdentity,
    *, sources: tuple | None = None,
) -> ClaimPhotoReport:
    """Build and persist the same report for staff and routing. Caller locks the receipt."""
    if sources is None:
        sources = _sources(cur, str(receipt_id), detector)
    report = _build_report(receipt_id, photo_count, selected_lines, detector, sources)
    cur.execute(
        """INSERT INTO public.claim_photo_reports AS existing (receipt_id, report_version, report)
           VALUES (%s, %s, %s)
           ON CONFLICT (receipt_id, report_version) DO UPDATE
           SET report = EXCLUDED.report, updated_at = clock_timestamp()
           WHERE existing.report IS DISTINCT FROM EXCLUDED.report""",
        (str(receipt_id), REPORT_VERSION, Json(report.model_dump(mode="json"))),
    )
    return report
