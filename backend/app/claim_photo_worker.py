"""Standalone runner for committed claim-photo receipts."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from functools import partial
import logging
import signal
from threading import Event

import httpx
import psycopg2

from app import claim_photo_authenticity as authenticity, claim_photo_verification as fingerprint, claim_photo_vision as vision
from app import claim_photo_routing as routing
from app import claim_credit_issuance as credit_issuance
from app.config import settings
from app.worker_monitor import Heartbeat, poll_delay

logger = logging.getLogger(__name__)


def _poll(name, process_batch, stop: Event, interval: float, dsn: str) -> None:
    heartbeat = Heartbeat(dsn, name)
    failures = 0
    while not stop.is_set():
        try:
            result = process_batch()
        except psycopg2.Error as exc:
            failures += 1
            logger.warning("Claim photo %s batch deferred (%s).", name, type(exc).__name__)
        else:
            failures = 0
            heartbeat.record()
            if result.completed or result.failed:
                logger.info("Claim photo %s completed=%d retryable_failures=%d.", name, result.completed, result.failed)
                if result.completed:
                    continue
        stop.wait(poll_delay(interval, failures))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Continuously process committed claim photo receipts.")
    parser.add_argument("--model", default=settings.claim_photo_vision_model_id,
                        help="Image-capable Bedrock model or inference profile (default: CLAIM_PHOTO_VISION_MODEL_ID).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=settings.log_level.upper())
    try:
        if args.model != args.model.strip() or not 1 <= len(args.model) <= 512:
            raise ValueError("Configure an image-capable Bedrock model identifier.")
        dsn = (settings.database_dsn or settings.database_url_sync).replace("postgresql+psycopg2://", "postgresql://", 1)
        detector = authenticity.configured_detector()
        providers = [vision.BedrockVision(args.model) for _ in range(settings.claim_photo_worker_vision_concurrency)]
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute("SELECT review_started_at, routing_attempts, routing_next_attempt_at FROM public.claim_photo_receipts LIMIT 0")
            cur.execute("SELECT inputs_digest FROM public.claim_photo_routing_decisions LIMIT 0")
            cur.execute("SELECT credit_reference FROM public.customer_credits LIMIT 0")
    except (ValueError, httpx.InvalidURL, psycopg2.Error) as exc:
        logger.error("Claim photo worker configuration or schema unavailable (%s).", type(exc).__name__)
        return 1

    batch = {"batch_size": settings.claim_photo_worker_batch_size,
             "retry_delay": settings.claim_photo_worker_retry_seconds}
    lanes = [
        ("fingerprint", partial(fingerprint.run_batch, dsn, track_review=True, **batch)),
        ("authenticity", partial(authenticity.run_batch, dsn, detector, require_fingerprints=True, **batch)),
        ("routing", partial(routing.run_batch, dsn, detector.identity, **batch)),
        ("credit", partial(credit_issuance.run_batch, dsn, **batch)),
    ]
    lanes.extend((f"vision-{index}", partial(vision.run_batch, dsn, provider, required_detector=detector.identity, **batch))
                 for index, provider in enumerate(providers, 1))
    stop = Event()
    previous_handlers = {
        signum: signal.signal(signum, lambda *_: stop.set()) for signum in (signal.SIGTERM, signal.SIGINT)
    }
    logger.info("Claim photo worker started with %d vision lanes.", len(providers))
    try:
        with ThreadPoolExecutor(max_workers=len(lanes), thread_name_prefix="claim-photo") as executor:
            futures = [executor.submit(_poll, name, process_batch, stop, settings.claim_photo_worker_poll_seconds, dsn)
                       for name, process_batch in lanes]
            try:
                for future in as_completed(futures):
                    future.result()
            finally:
                stop.set()
    except Exception as exc:
        logger.error("Claim photo worker stopped (%s).", type(exc).__name__)
        return 1
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
