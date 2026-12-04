"""Private, one-shot claim photo analysis. Run from backend with
python -m app.claim_photo_verification --batch-size 25

Version 1 hashes exact original bytes with SHA-256. Its 64-bit horizontal dHash
applies EXIF orientation, composites a 9x8 Lanczos sample on white, converts
it to grayscale and records left < right for each adjacent pair in row order.
Near matches allow up to 5 differing bits, a conservative starting point for
minor re-encodes. Both dHashes must have 8-56 set bits to avoid matching flat
or nearly monotonic samples. This guard does not affect exact matches.
Metadata and image similarities are review observations, independent of any
fraud or authenticity assessment.
"""

import argparse
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import logging
import re

import psycopg2
from psycopg2.extras import Json
from PIL import ExifTags, Image, ImageOps

from app.claim_photos import FORMATS, MAX_PIXELS
from app.config import settings

ANALYSIS_VERSION = 1
MAX_BATCH_SIZE = 100
NEAR_MATCH_DISTANCE = 5
MIN_HASH_SET_BITS = 8
# Separate advisory-lock namespace for atomic match publication per version.
MATCH_LOCK_NAMESPACE = 0x45564944
CAMERA_TAGS = (
    ExifTags.Base.Make, ExifTags.Base.Model, ExifTags.Base.LensMake, ExifTags.Base.LensModel,
    ExifTags.Base.ExposureTime, ExifTags.Base.FNumber,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImageAnalysis:
    sha256: bytes
    dhash: str
    has_exif: bool
    camera_fields: tuple[str, ...]
    software_tags: dict[str, str]
    capture_local_time: datetime | None
    capture_offset_minutes: int | None
    delivery_relation: str


@dataclass(frozen=True)
class BatchResult:
    completed: int
    failed: int


def _dhash(image: Image.Image) -> str:
    ImageOps.exif_transpose(image, in_place=True)
    with image.convert("RGBA") as rgba, rgba.resize((9, 8), Image.Resampling.LANCZOS) as sample:
        with Image.new("RGBA", sample.size, "white") as matte:
            matte.alpha_composite(sample)
            with matte.convert("L") as gray:
                pixels = gray.tobytes()
    return "".join(
        "1" if pixels[index] < pixels[index + 1] else "0"
        for row in range(8) for index in range(row * 9, row * 9 + 8)
    )


def _software_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value[:256] if char.isprintable()).strip()[:128]


def _capture_time(tags) -> tuple[datetime | None, int | None]:
    value = tags.get(ExifTags.Base.DateTimeOriginal)
    if not isinstance(value, str):
        return None, None
    try:
        local = datetime.strptime(value.strip(), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None, None

    offset = tags.get(ExifTags.Base.OffsetTimeOriginal)
    if not isinstance(offset, str):
        return local, None
    offset = offset.strip()
    # Require an explicit, valid offset and treat a negative zero as unknown.
    match = re.fullmatch(r"([+-])(\d{2}):([0-5]\d)", offset, flags=re.ASCII)
    if not match or offset == "-00:00":
        return local, None
    sign, hours, minutes = match.groups()
    offset_minutes = int(hours) * 60 + int(minutes)
    if offset_minutes > 14 * 60:
        return local, None
    return local, -offset_minutes if sign == "-" else offset_minutes


def _delivery_relation(local: datetime | None, offset: int | None, delivered_at: datetime | None) -> str:
    if local is None or offset is None or delivered_at is None or delivered_at.utcoffset() is None:
        return "not_comparable"
    try:
        captured = local.replace(tzinfo=timezone(timedelta(minutes=offset))).astimezone(timezone.utc)
        delivered = delivered_at.astimezone(timezone.utc)
    except OverflowError:
        return "not_comparable"
    if captured < delivered:
        return "before_delivery"
    if captured > delivered:
        return "after_delivery"
    return "at_delivery"


def analyze_image(original: bytes, delivered_at: datetime | None) -> ImageAnalysis:
    digest = sha256(original).digest()
    with Image.open(BytesIO(original), formats=FORMATS) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
            raise ValueError("Photo is outside the supported verification limits.")
        image.load()
        exif = image.getexif()
        has_exif = bool(exif or image.info.get("exif"))
        camera_ifd = exif.get_ifd(ExifTags.IFD.Exif)
        camera_fields = tuple(
            tag.name for tag in CAMERA_TAGS
            if any(group.get(tag) not in (None, "", b"") for group in (exif, camera_ifd))
        )
        software = {}
        if value := _software_text(exif.get(ExifTags.Base.Software)):
            software["exif_software"] = value
        if image.format == "PNG" and (value := _software_text(image.text.get("Software"))):
            software["png_software"] = value
        # Keep the offset tied to the original capture timestamp from the same IFD.
        capture_tags = camera_ifd if ExifTags.Base.DateTimeOriginal in camera_ifd else exif
        local, offset = _capture_time(capture_tags)
        return ImageAnalysis(
            digest, _dhash(image), has_exif, camera_fields, software, local, offset,
            _delivery_relation(local, offset, delivered_at),
        )


def _publish(cur, object_key: str, claim_id: str, order_id: int, analysis: ImageAnalysis) -> None:
    # Two workers may hash different photos together. Serialize result publication
    # so the second match query sees the first committed result at READ COMMITTED.
    cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (MATCH_LOCK_NAMESPACE, ANALYSIS_VERSION))
    cur.execute(
        """INSERT INTO public.claim_photo_analyses AS existing
           (analysis_version, object_key, status, sha256, dhash, has_exif, camera_fields, software_tags,
            capture_local_time, capture_offset_minutes, delivery_relation)
           VALUES (%s, %s, 'complete', %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (analysis_version, object_key) DO UPDATE
           SET status = EXCLUDED.status, attempted_at = clock_timestamp(), sha256 = EXCLUDED.sha256,
               dhash = EXCLUDED.dhash, has_exif = EXCLUDED.has_exif, camera_fields = EXCLUDED.camera_fields,
               software_tags = EXCLUDED.software_tags, capture_local_time = EXCLUDED.capture_local_time,
               capture_offset_minutes = EXCLUDED.capture_offset_minutes, delivery_relation = EXCLUDED.delivery_relation
           WHERE existing.status = 'retryable'
           RETURNING object_key""",
        (ANALYSIS_VERSION, object_key, psycopg2.Binary(analysis.sha256), analysis.dhash, analysis.has_exif,
         list(analysis.camera_fields), Json(analysis.software_tags), analysis.capture_local_time,
         analysis.capture_offset_minutes, analysis.delivery_relation),
    )
    if cur.fetchone() is None:
        return
    cur.execute(
        """WITH candidates AS (
               SELECT prior.object_key, prior.sha256 = incoming.sha256 AS exact,
                      bit_count(prior.dhash # incoming.dhash) AS distance,
                      bit_count(prior.dhash) AS prior_set_bits, bit_count(incoming.dhash) AS incoming_set_bits,
                      CASE WHEN claim.id = %(claim_id)s THEN 'same_claim'
                           WHEN claim.order_id = %(order_id)s THEN 'different_claim_same_order'
                           ELSE 'different_order' END AS scope
               FROM public.claim_photo_analyses incoming
               JOIN public.claim_photo_analyses prior
                 ON prior.analysis_version = incoming.analysis_version AND prior.object_key <> incoming.object_key
               JOIN public.claim_photo_objects obj ON obj.object_key = prior.object_key
               JOIN public.claim_photo_receipts receipt ON receipt.id = obj.receipt_id
               JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
               WHERE incoming.analysis_version = %(version)s AND incoming.object_key = %(object_key)s
                 AND prior.status = 'complete'
           )
           INSERT INTO public.claim_photo_matches
               (analysis_version, object_a, object_b, kind, scope, hamming_distance)
           SELECT %(version)s, LEAST(%(object_key)s::uuid, object_key), GREATEST(%(object_key)s::uuid, object_key),
                  CASE WHEN exact THEN 'exact_reuse' ELSE 'visual_similarity' END, scope, distance
           FROM candidates
           WHERE exact OR (distance <= %(threshold)s
                    AND prior_set_bits BETWEEN %(min_bits)s AND 64 - %(min_bits)s
                    AND incoming_set_bits BETWEEN %(min_bits)s AND 64 - %(min_bits)s)""",
        {"version": ANALYSIS_VERSION, "object_key": object_key, "claim_id": claim_id, "order_id": order_id,
         "threshold": NEAR_MATCH_DISTANCE, "min_bits": MIN_HASH_SET_BITS},
    )


def _record_retry(cur, object_key: str) -> None:
    cur.execute(
        """INSERT INTO public.claim_photo_analyses AS existing (analysis_version, object_key, status)
           SELECT %s, object_key, 'retryable' FROM public.claim_photo_objects WHERE object_key = %s
           ON CONFLICT (analysis_version, object_key) DO UPDATE SET attempted_at = clock_timestamp()
           WHERE existing.status = 'retryable'""",
        (ANALYSIS_VERSION, object_key),
    )


def _mark_review_started(dsn: str, receipt_id: str) -> None:
    # Publish the marker before decoding, independently of the fingerprint's object lock.
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '5s'")
        cur.execute(
            """UPDATE public.claim_photo_receipts SET review_started_at = clock_timestamp()
               WHERE id = %s AND review_started_at IS NULL""",
            (receipt_id,),
        )


def run_batch(
    dsn: str, batch_size: int = 25, *, retry_delay: float = 0, track_review: bool = False,
) -> BatchResult:
    """Process up to batch_size originals, committing each result and its pairs together."""
    if not 1 <= batch_size <= MAX_BATCH_SIZE:
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")
    completed = failed = 0
    with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn:
        conn.set_session(isolation_level="READ COMMITTED")
        with conn, conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute(
                """SELECT obj.object_key FROM public.claim_photo_objects obj
                   JOIN public.claim_photo_receipts receipt ON receipt.id = obj.receipt_id
                   LEFT JOIN public.claim_photo_analyses result
                     ON result.object_key = obj.object_key AND result.analysis_version = %s
                   WHERE result.status IS NULL
                      OR (result.status = 'retryable'
                          AND result.attempted_at <= statement_timestamp() - %s * interval '1 second')
                   ORDER BY result.attempted_at NULLS FIRST, receipt.received_at, receipt.id, obj.position
                   LIMIT %s""",
                (ANALYSIS_VERSION, retry_delay, batch_size),
            )
            keys = [key for (key,) in cur.fetchall()]

        for key in keys:
            try:
                with conn, conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '30s'")
                    cur.execute(
                        f"""SELECT obj.original, claim.id, claim.order_id, orders.delivered_at, receipt.id,
                                  {"receipt.review_started_at" if track_review else "NULL"}
                           FROM public.claim_photo_objects obj
                           JOIN public.claim_photo_receipts receipt ON receipt.id = obj.receipt_id
                           JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
                           JOIN public.orders ON orders.id = claim.order_id
                           WHERE obj.object_key = %s AND NOT EXISTS (
                               SELECT 1 FROM public.claim_photo_analyses
                               WHERE analysis_version = %s AND object_key = obj.object_key
                                 AND (status = 'complete'
                                      OR attempted_at > statement_timestamp() - %s * interval '1 second')
                           )
                           FOR NO KEY UPDATE OF obj SKIP LOCKED""",
                        (key, ANALYSIS_VERSION, retry_delay),
                    )
                    if (photo := cur.fetchone()) is None:
                        continue
                    original, claim_id, order_id, delivered_at, receipt_id, started_at = photo
                    if track_review and started_at is None:
                        _mark_review_started(dsn, receipt_id)
                    _publish(cur, key, claim_id, order_id, analyze_image(bytes(original), delivered_at))
                completed += 1
            except Exception as exc:
                failed += 1
                logger.warning("Claim photo analysis deferred (%s).", type(exc).__name__)
                # A separate transaction records failures after any partial result rolled back.
                try:
                    with conn, conn.cursor() as cur:
                        cur.execute("SET LOCAL statement_timeout = '30s'")
                        _record_retry(cur, key)
                except psycopg2.Error as retry_exc:
                    logger.warning("Could not record a claim photo retry (%s).", type(retry_exc).__name__)
    return BatchResult(completed, failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze a bounded batch of private claim photos.")
    parser.add_argument("--batch-size", type=int, choices=range(1, MAX_BATCH_SIZE + 1), metavar="1-100", default=25)
    args = parser.parse_args(argv)
    try:
        dsn = settings.database_dsn or settings.database_url_sync
        result = run_batch(dsn.replace("postgresql+psycopg2://", "postgresql://", 1), args.batch_size)
    except (ValueError, psycopg2.Error) as exc:
        logger.error("Claim photo verification unavailable (%s).", type(exc).__name__)
        return 1
    print(f"Analysis v{ANALYSIS_VERSION}: completed={result.completed}, retryable_failures={result.failed}")
    return int(result.failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
