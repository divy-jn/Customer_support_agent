"""Owner-scoped progress for a single committed receipt."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from app.claim_photo_authenticity import configured_detector_identity
from app.claim_photo_report import CURRENT_ROUTING_DECISION, REPORT_INPUTS_JOIN, report_input_parameters
from app.claim_photos import CustomerId, _transaction

router = APIRouter()


class ReceiptProgress(BaseModel):
    receipt_id: UUID
    processing_status: Literal["received", "reviewing", "review_complete"]
    specialist_review_requested: Literal[True] | None = None


@router.get("/claims/{claim_id}/photo-receipts/{receipt_id}/processing-status", response_model_exclude_none=True)
def get_receipt_processing_status(
    claim_id: UUID, receipt_id: UUID, response: Response, customer_id: CustomerId,
) -> ReceiptProgress:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        detector = configured_detector_identity()
    except ValueError as exc:
        raise HTTPException(503, "Photo review status is temporarily unavailable.") from exc
    with _transaction() as cur:
        cur.execute(
            f"""SELECT CASE
                    WHEN vision.status = 'complete' AND photos.complete = receipt.photo_count
                         AND photos.photo_total = receipt.photo_count
                         AND (EXISTS {CURRENT_ROUTING_DECISION} OR EXISTS (
                             SELECT 1 FROM public.claim_photo_receipts newer
                             WHERE newer.claim_id = receipt.claim_id AND newer.evidence_step = receipt.evidence_step
                               AND newer.attempt > receipt.attempt
                         )) THEN 'review_complete'
                    WHEN receipt.review_started_at IS NOT NULL OR vision.status IS NOT NULL OR photos.started
                         THEN 'reviewing'
                    ELSE 'received'
                END,
                EXISTS (
                    SELECT 1 FROM public.claim_photo_review_routes route
                    WHERE route.receipt_id = receipt.id AND route.review_requested_at IS NOT NULL
                )
                FROM public.claim_photo_receipts receipt
                JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
                LEFT JOIN public.claim_photo_vision_checks vision
                  ON vision.receipt_id = receipt.id AND vision.analysis_version = %(vision)s
                {REPORT_INPUTS_JOIN}
                CROSS JOIN LATERAL (
                    SELECT count(*) FILTER (WHERE fingerprint.status = 'complete' AND detector.status = 'complete')
                               AS complete,
                           count(*) AS photo_total,
                           bool_or(fingerprint.status IS NOT NULL OR detector.status IS NOT NULL) AS started
                    FROM public.claim_photo_objects photo
                    LEFT JOIN public.claim_photo_analyses fingerprint ON fingerprint.object_key = photo.object_key
                        AND fingerprint.analysis_version = %(fingerprint)s
                    LEFT JOIN public.claim_photo_authenticity_checks detector ON detector.object_key = photo.object_key
                        AND detector.detector = %(detector)s AND detector.detector_version = %(detector_version)s
                    WHERE photo.receipt_id = receipt.id
                ) photos
                WHERE receipt.id = %(receipt)s AND receipt.claim_id = %(claim)s AND claim.customer_id = %(owner)s""",
            {**report_input_parameters(detector), "receipt": str(receipt_id), "claim": str(claim_id), "owner": customer_id},
        )
        row = cur.fetchone()
        if row is None:
            raise HTTPException(404, "This photo receipt is unavailable.")
    return ReceiptProgress(receipt_id=receipt_id, processing_status=row[0],
                           specialist_review_requested=True if row[1] else None)
