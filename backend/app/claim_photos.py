"""Customer photo evidence and its private PostgreSQL transaction."""

import logging
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal
from uuid import UUID

import psycopg2
from anyio import CapacityLimiter, to_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from PIL import Image
from pydantic import BaseModel
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.claim_assessment import _next_step
from app.config import settings
from app.dependencies import verify_customer_token

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_FILES = 4
MAX_FILE_BYTES = 5 * 1024**2
MAX_BATCH_BYTES = 12 * 1024**2
MAX_BODY_BYTES = MAX_BATCH_BYTES + 64 * 1024
MAX_PIXELS = 16_000_000
FORMATS = ("JPEG", "PNG")
EVIDENCE_STEP = "evidence_required"

CustomerId = Annotated[int, Depends(verify_customer_token)]
RequestId = Annotated[UUID, Header(alias="Idempotency-Key")]


class PhotoReceipt(BaseModel):
    status: Literal["photos_received"] = "photos_received"
    message: Literal["Photos received."] = "Photos received."
    receipt_id: UUID
    photo_count: int
    received_at: datetime


class AwaitingPhotos(BaseModel):
    status: Literal["awaiting_photos"] = "awaiting_photos"


def _receipt(row) -> PhotoReceipt:
    receipt_id, photo_count, received_at = row
    return PhotoReceipt(receipt_id=receipt_id, photo_count=photo_count, received_at=received_at)


@contextmanager
def _transaction(*, readonly: bool = False, unavailable: str = "Photo evidence is temporarily unavailable."):
    try:
        dsn = settings.database_dsn or settings.database_url_sync
        dsn = dsn.replace("postgresql+psycopg2://", "postgresql://", 1)
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn, conn.cursor() as cur:
            conn.set_session(isolation_level="REPEATABLE READ" if readonly else "READ COMMITTED", readonly=readonly)
            cur.execute("SET LOCAL statement_timeout = '10s'")
            yield cur
    except (psycopg2.Error, ValueError) as exc:
        logger.warning("Claim photo storage unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, unavailable) from exc


def _claim_facts(cur, customer_id: int, claim_id: str) -> dict:
    cur.execute("SELECT public.load_claim_assessment(%s, %s)", (customer_id, claim_id))
    facts = cur.fetchone()[0]
    if facts is None:
        raise HTTPException(404, "This completed claim is unavailable.")
    return facts


def _require_photo_step(facts: dict) -> None:
    next_step, message = _next_step(facts, datetime.now(timezone.utc))
    if next_step != EVIDENCE_STEP:
        raise HTTPException(409, {"code": "photos_not_eligible", "next_step": next_step, "message": message})


def _validate_image(content: bytes) -> str:
    try:
        with Image.open(BytesIO(content), formats=FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                raise HTTPException(413, f"A photo exceeds {MAX_PIXELS:,} decoded pixels.")
            if getattr(image, "is_animated", False):
                raise HTTPException(422, "Each photo must be a still JPEG or PNG.")
            image.verify()
        # Pillow's verify() checks file structure. Reopen to force pixel decoding.
        with Image.open(BytesIO(content), formats=FORMATS) as image:
            image.load()
            return image.format
    except Image.DecompressionBombError as exc:
        raise HTTPException(413, f"A photo exceeds {MAX_PIXELS:,} decoded pixels.") from exc
    except (OSError, SyntaxError, ValueError, OverflowError) as exc:
        raise HTTPException(422, "Each photo must be a valid still JPEG or PNG.") from exc


def _submit(customer_id: int, claim_id: str, request_id: str, uploads: list[UploadFile]) -> PhotoReceipt:
    contents = [upload.file.read() for upload in uploads]
    # Each file contributes one fixed-width digest. File order is part of the request.
    digest = sha256(b"".join(sha256(content).digest() for content in contents)).digest()

    with _transaction() as cur:
        # Serialize attempt allocation and replay checks across all API workers.
        cur.execute(
            """SELECT id FROM public.order_triage_claims
               WHERE id = %s AND customer_id = %s AND step = 'review' FOR NO KEY UPDATE""",
            (claim_id, customer_id),
        )
        if cur.fetchone() is None:
            raise HTTPException(404, "This completed claim is unavailable.")
        facts = _claim_facts(cur, customer_id, claim_id)

        cur.execute(
            """SELECT id, photo_count, received_at, content_digest
               FROM public.claim_photo_receipts
               WHERE claim_id = %s AND evidence_step = %s AND request_id = %s""",
            (claim_id, EVIDENCE_STEP, request_id),
        )
        if (existing := cur.fetchone()) is not None:
            if bytes(existing[3]) != digest:
                raise HTTPException(409, {"code": "request_id_conflict", "message": "This request ID was already used."})
            return _receipt(existing[:3])

        _require_photo_step(facts)
        cur.execute(
            """SELECT COALESCE(MAX(attempt), 0) FROM public.claim_photo_receipts
               WHERE claim_id = %s AND evidence_step = %s""",
            (claim_id, EVIDENCE_STEP),
        )
        attempt = cur.fetchone()[0] + 1
        if attempt > settings.claim_photo_max_attempts:
            raise HTTPException(409, {"code": "attempt_limit", "message": "The photo submission limit has been reached."})

        formats = [_validate_image(content) for content in contents]
        cur.execute(
            """INSERT INTO public.claim_photo_receipts
               (claim_id, evidence_step, request_id, content_digest, attempt, photo_count)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, photo_count, received_at""",
            (claim_id, EVIDENCE_STEP, request_id, psycopg2.Binary(digest), attempt, len(contents)),
        )
        receipt = _receipt(cur.fetchone())
        for position, (content, image_format) in enumerate(zip(contents, formats), start=1):
            cur.execute(
                """INSERT INTO public.claim_photo_objects (receipt_id, position, image_format, original)
                   VALUES (%s, %s, %s, %s)""",
                (str(receipt.receipt_id), position, image_format, psycopg2.Binary(content)),
            )
        return receipt


@router.get("/claims/{claim_id}/photos")
def get_claim_photos(
    claim_id: UUID, response: Response, customer_id: CustomerId,
    request_id: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
) -> PhotoReceipt | AwaitingPhotos:
    """Return the matching receipt for a key, or the latest receipt when no key is supplied."""
    response.headers["Cache-Control"] = "no-store"
    with _transaction() as cur:
        facts = _claim_facts(cur, customer_id, str(claim_id))
        if request_id is None:
            cur.execute(
                """SELECT id, photo_count, received_at FROM public.claim_photo_receipts
                   WHERE claim_id = %s AND evidence_step = %s ORDER BY attempt DESC LIMIT 1""",
                (str(claim_id), EVIDENCE_STEP),
            )
        else:
            cur.execute(
                """SELECT id, photo_count, received_at FROM public.claim_photo_receipts
                   WHERE claim_id = %s AND evidence_step = %s AND request_id = %s""",
                (str(claim_id), EVIDENCE_STEP, str(request_id)),
            )
        if (existing := cur.fetchone()) is not None:
            return _receipt(existing)
        _require_photo_step(facts)
        return AwaitingPhotos()


class _BodyTooLarge(MultiPartException):
    pass


async def _bounded_body(request: Request):
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_BODY_BYTES:
            raise _BodyTooLarge("Photo request is too large.")
        yield chunk


@router.post(
    "/claims/{claim_id}/photos",
    openapi_extra={
        "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
            "type": "object",
            "required": ["photos"],
            "properties": {"photos": {
                "type": "array", "minItems": 1, "maxItems": MAX_FILES,
                "items": {"type": "string", "format": "binary"},
            }},
        }}}},
    },
)
async def submit_claim_photos(
    claim_id: UUID, request_id: RequestId, request: Request, response: Response, customer_id: CustomerId,
) -> PhotoReceipt:
    """Accept one ordered batch of photos for an eligible completed claim."""
    media_type, _ = parse_options_header(request.headers.get("content-type", ""))
    if media_type != b"multipart/form-data":
        raise HTTPException(415, "Send photos as multipart/form-data.")

    try:
        form = await MultiPartParser(request.headers, _bounded_body(request), max_files=MAX_FILES, max_fields=0).parse()
    except _BodyTooLarge as exc:
        raise HTTPException(413, "Photo request is too large.") from exc
    except (MultiPartException, MultipartParseError) as exc:
        raise HTTPException(422, f"Send one to {MAX_FILES} files in the photos field.") from exc

    try:
        uploads = form.getlist("photos")
        if not uploads or len(uploads) != len(form.multi_items()) or any(
            not isinstance(upload, UploadFile) or not upload.size for upload in uploads
        ):
            raise HTTPException(422, f"Send one to {MAX_FILES} non-empty files in the photos field.")
        sizes = [upload.size for upload in uploads]
        if max(sizes) > MAX_FILE_BYTES or sum(sizes) > MAX_BATCH_BYTES:
            raise HTTPException(413, "Photos must fit within 5 MiB each and 12 MiB per batch.")

        if not hasattr(request.app.state, "claim_photo_workers"):
            request.app.state.claim_photo_workers = CapacityLimiter(2)
        response.headers["Cache-Control"] = "no-store"
        return await to_thread.run_sync(
            _submit, customer_id, str(claim_id), str(request_id), uploads,
            limiter=request.app.state.claim_photo_workers,
        )
    finally:
        await form.close()
