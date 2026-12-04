"""End-to-end receipt processing with the standalone runner and disposable PostgreSQL."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app.config import settings
from app.main import app
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photo_verification import _rows
from tests.test_claim_photos import _auth, _completed_claim, _image, _refresh, _row, _upload, claims
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner

pytestmark = pytest.mark.requires_postgres


class FakeVision:
    """Only the test order number reaches the loopback controller."""

    def __init__(self, model_id):
        self.model_id = model_id

    def analyze(self, facts, photos):
        try:
            with urlopen(f"{os.environ['TEST_PHOTO_VISION_URL']}/{facts.order_number}", timeout=20) as response:
                response.read()
        except HTTPError as exc:
            if exc.code == 504:
                raise TimeoutError("Synthetic vision timeout.") from exc
            raise
        return json.dumps({
            "product_model": {"status": "supported", "observation": "Synthetic product label.", "photo_positions": [1]},
            "reported_issue": {"status": "inconclusive", "observation": "Issue is outside the frame.", "photo_positions": []},
            "invoice_label": {"status": "inconclusive", "observation": "No visible slip.", "photo_positions": []},
        })


class VisionController:
    def __init__(self):
        self.block_order = None
        self.fail_first = False
        self.started = Event()
        self.release = Event()
        self._calls = []
        self._lock = Lock()

    def record(self, order):
        with self._lock:
            self._calls.append((order, monotonic()))
            return sum(number == order for number, _ in self._calls)

    def calls(self, order):
        with self._lock:
            return [called_at for number, called_at in self._calls if number == order]


@pytest.fixture
def fake_vision_service():
    state = VisionController()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            order = int(self.path[1:])
            first = state.record(order) == 1
            if first and order == state.block_order:
                state.started.set()
                state.release.wait(18)
            self.send_response(504 if first and order == state.block_order and state.fail_first else 200)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield state
        finally:
            state.release.set()
            server.shutdown()
            thread.join(5)


@contextmanager
def _start_worker(dsn, provider, tmp_path, name, *, retry_seconds=2):
    log_path = tmp_path / f"{name}.log"
    env = {
        **os.environ,
        "DATABASE_URL": dsn,
        "CLAIM_AUTHENTICITY_PROVIDER": "local",
        "CLAIM_PHOTO_VISION_MODEL_ID": "fake-vision",
        "CLAIM_PHOTO_WORKER_POLL_SECONDS": "0.05",
        "CLAIM_PHOTO_WORKER_RETRY_SECONDS": str(retry_seconds),
        "CLAIM_PHOTO_WORKER_VISION_CONCURRENCY": "2",
        "TEST_PHOTO_VISION_URL": provider.url,
        "PYTHONUNBUFFERED": "1",
    }
    bootstrap = (
        "from app import claim_photo_worker as worker; "
        "from tests.test_claim_photo_worker import FakeVision; "
        "worker.vision.BedrockVision = FakeVision; raise SystemExit(worker.main())"
    )
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-c", bootstrap], cwd=Path(__file__).resolve().parents[1],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            yield process, log_path
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)


def _wait_for(check, expected, *workers):
    deadline = monotonic() + 20
    while monotonic() < deadline:
        for process, log in workers:
            assert process.poll() is None, log.read_text(encoding="utf-8", errors="replace")
        seen = check()
        if seen == expected:
            return
        sleep(0.05)
    pytest.fail(f"Expected {expected!r}, last observed {seen!r}.")


def _status_path(claim, receipt):
    return f"/api/v1/claims/{claim[1]}/photo-receipts/{receipt}/processing-status"


def _progress(claim, receipt):
    response = TestClient(app).get(_status_path(claim, receipt), headers=_auth(claim[0]))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {"receipt_id": receipt, "processing_status": response.json()["processing_status"]}
    return response.json()["processing_status"]


def _post(claim, *images):
    result = _upload(claim, *images)
    assert result.status_code == 200, result.text
    return result.json()


def _checks(dsn, receipt):
    return _rows(
        dsn, """SELECT photo.position, fingerprint.status AS fingerprint, detector.status AS authenticity,
                       detector.findings AS authenticity_findings, vision.status AS vision, vision.findings,
                       fingerprint.attempted_at, detector.completed_at AS detector_completed_at,
                       vision.completed_at AS vision_completed_at
                FROM public.claim_photo_objects photo
                LEFT JOIN public.claim_photo_analyses fingerprint ON fingerprint.object_key = photo.object_key
                LEFT JOIN public.claim_photo_authenticity_checks detector ON detector.object_key = photo.object_key
                LEFT JOIN public.claim_photo_vision_checks vision ON vision.receipt_id = photo.receipt_id
                WHERE photo.receipt_id = %s ORDER BY photo.position""", (receipt,),
    )


def test_seeded_d07_committed_before_startup_is_reviewed_and_restart_preserves_results(
    monkeypatch, tmp_path, fake_vision_service,
):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in for the seeded worker test.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    before, marker, _ = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8").partition("-- BEGIN CLAIM PHOTO PROCESSING")
    assert marker
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
        cur.execute(before)
    seed = run_seed()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        claim = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
    try:
        upload = _post(claim, _image(color="blue"), _image(color="green"))
        receipt = upload["receipt_id"]
        assert rebuild_main(["--add-claim-photo-processing"]) == 0
        assert rebuild_main(["--add-claim-photo-processing"]) == 0
        assert _progress(claim, receipt) == "received"
        fake_vision_service.block_order = 7
        with _start_worker(dsn, fake_vision_service, tmp_path, "first-run") as worker:
            _wait_for(fake_vision_service.started.is_set, True, worker)
            assert _progress(claim, receipt) == "reviewing"
            working = _checks(dsn, receipt)
            assert len(working) == 2
            assert all((row["fingerprint"], row["authenticity"], row["vision"]) == ("complete", "complete", "processing")
                       for row in working)
            fake_vision_service.release.set()
            _wait_for(lambda: _progress(claim, receipt), "review_complete", worker)
        results = _checks(dsn, receipt)
        assert results[0]["authenticity_findings"]["ai_generation"]["status"] == "inconclusive"
        assert results[0]["findings"]["reported_issue"]["status"] == "inconclusive"
        assert _refresh(claim).json() == upload
        for path, headers in (
            (_status_path(claim, receipt), _auth(claim[0] + 1)),
            (_status_path((claim[0], uuid4()), receipt), _auth(claim[0])),
        ):
            assert TestClient(app).get(path, headers=headers).status_code == 404

        later = _post(claim, _image(color="gold"))["receipt_id"]
        assert _progress(claim, later) == "received"
        assert _progress(claim, receipt) == "review_complete"
        with _start_worker(dsn, fake_vision_service, tmp_path, "restart") as restarted:
            _wait_for(lambda: _progress(claim, later), "review_complete", restarted)
        assert len(fake_vision_service.calls(7)) == 2
        assert _checks(dsn, receipt) == results
        assert run_seed(verify=True) == seed
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.conversations WHERE id = "
                        "(SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)", (claim[1],))
            cur.execute("ALTER TABLE public.claim_photo_receipts DROP COLUMN IF EXISTS review_started_at")


def test_competing_workers_retry_vision_timeout_without_blocking_another_receipt(
    test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch,
):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    first, second, _ = claims
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        first_order, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (first[1],))
        second_order, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (second[1],))
        cur.execute("UPDATE public.payment_records SET status = 'captured' WHERE order_id = %s", (second_order,))

    first_receipt = _post(first, _image(color="maroon"))["receipt_id"]
    fake_vision_service.block_order = first_order
    fake_vision_service.fail_first = True
    with _start_worker(dsn, fake_vision_service, tmp_path, "slow-runner") as slow:
        _wait_for(fake_vision_service.started.is_set, True, slow)
        with _start_worker(dsn, fake_vision_service, tmp_path, "competing-runner") as competitor:
            try:
                _wait_for(lambda: "worker started" in competitor[1].read_text(encoding="utf-8"), True, slow, competitor)
                second_receipt = _post(second, _image(color="pink"))["receipt_id"]
                _wait_for(lambda: _progress(second, second_receipt), "review_complete", slow, competitor)
                assert _progress(first, first_receipt) == "reviewing"
                assert len(fake_vision_service.calls(first_order)) == len(fake_vision_service.calls(second_order)) == 1
                released_at = monotonic()
                fake_vision_service.release.set()
                _wait_for(lambda: _checks(dsn, first_receipt)[0]["vision"], "retryable", slow, competitor)
                pending = _checks(dsn, first_receipt)[0]
                assert pending["findings"] is None and pending["vision_completed_at"] is None
                assert _progress(first, first_receipt) == "reviewing"
                _wait_for(lambda: _progress(first, first_receipt), "review_complete", slow, competitor)
                _, retried_at = fake_vision_service.calls(first_order)
                assert retried_at >= released_at + 2
                assert len(fake_vision_service.calls(second_order)) == 1
            finally:
                fake_vision_service.release.set()
