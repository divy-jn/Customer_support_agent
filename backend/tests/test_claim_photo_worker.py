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
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app import claim_photo_authenticity as authenticity, claim_photo_routing as routing
from app.config import settings
from app.main import app
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photo_verification import _rows
from tests.test_claim_photo_report import _run_checks, _staff_report, _ticket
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
                outcome = response.read().decode()
        except HTTPError as exc:
            if exc.code == 504:
                raise TimeoutError("Synthetic vision timeout.") from exc
            raise
        return json.dumps({
            "product_model": {
                "status": "contradicted" if outcome == "flagged" else "supported",
                "observation": "Synthetic product label.", "photo_positions": [1],
            },
            "reported_issue": {
                "status": "supported" if outcome == "verified" else "inconclusive",
                "observation": "Synthetic issue evidence." if outcome == "verified" else "Issue is outside the frame.",
                "photo_positions": [1] if outcome == "verified" else [],
            },
            "invoice_label": {"status": "inconclusive", "observation": "No visible slip.", "photo_positions": []},
        })


class VisionController:
    def __init__(self):
        self.block_order = None
        self.fail_first = False
        self.started = Event()
        self.release = Event()
        self.outcomes = {}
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
            self.wfile.write(state.outcomes.get(order, "review").encode())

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
def _start_worker(dsn, provider, tmp_path, name, *, retry_seconds=2, detector="local"):
    log_path = tmp_path / f"{name}.log"
    env = {
        **os.environ,
        "DATABASE_URL": dsn,
        "CLAIM_AUTHENTICITY_PROVIDER": detector,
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


def _wait_for(check, expected, *workers, timeout=20):
    deadline = monotonic() + timeout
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
    return _progress_response(claim, receipt)["processing_status"]


def _progress_response(claim, receipt):
    response = TestClient(app).get(_status_path(claim, receipt), headers=_auth(claim[0]))
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    assert result["receipt_id"] == receipt
    assert set(result) <= {"receipt_id", "processing_status", "specialist_review_requested"}
    return result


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


def _claim_link(dsn, claim):
    return _rows(
        dsn, """SELECT claim.order_id, chat.session_id FROM public.order_triage_claims claim
                JOIN public.conversations chat ON chat.id = claim.conversation_id WHERE claim.id = %s""",
        (claim[1],),
    )[0]


def _routes(dsn, claim):
    return _rows(
        dsn, """SELECT receipt.id::text AS receipt, route.ticket_id, route.review_requested_at,
                       route.match_count, encode(decision.inputs_digest, 'hex') AS inputs_digest,
                       decision.verification_status AS status
                FROM public.claim_photo_receipts receipt
                JOIN public.claim_photo_review_routes route ON route.receipt_id = receipt.id
                JOIN LATERAL (
                    SELECT inputs_digest, verification_status FROM public.claim_photo_routing_decisions
                    WHERE receipt_id = route.receipt_id AND report_version = route.report_version
                    ORDER BY decided_at DESC LIMIT 1
                ) decision ON true
                WHERE receipt.claim_id = %s ORDER BY receipt.attempt""",
        (claim[1],),
    )


def _wait_for_route(dsn, claim, receipt, *workers, timeout=20):
    # The poll helper checks every 50 ms. Use the database for synchronization and
    # exercise the HTTP contract after the commit without exhausting the API rate limit.
    _wait_for(lambda: any(route["receipt"] == receipt for route in _routes(dsn, claim)), True, *workers, timeout=timeout)
    assert _progress(claim, receipt) == "review_complete"


def _handoffs(dsn, claim):
    session = _claim_link(dsn, claim)["session_id"]
    return _rows(
        dsn, """SELECT h.ticket_id, h.client_request_id, h.completed_at, ticket.status, ticket.assigned_agent
                FROM public.pending_handoffs h JOIN public.tickets ticket ON ticket.id = h.ticket_id
                WHERE h.customer_id = %s AND h.session_id = %s ORDER BY h.created_at""",
        (claim[0], session),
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
        assert _row(cur, "SELECT to_regclass('public.claim_photo_review_routes')") == (None,)
    seed = run_seed()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        claim = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
    try:
        upload = _post(claim, _image(color="blue"), _image(color="green"))
        receipt = upload["receipt_id"]
        assert rebuild_main(["--add-claim-photo-processing"]) == 0
        assert rebuild_main(["--add-claim-photo-processing"]) == 0
        assert rebuild_main(["--add-claim-photo-routing"]) == 0
        assert rebuild_main(["--add-claim-photo-routing"]) == 0
        # The standalone worker also runs credit issuance and checks its schema at startup.
        assert rebuild_main(["--add-claim-resolution-offers"]) == 0
        assert run_seed(verify=True) == seed
        assert _progress(claim, receipt) == "received"
        assert not _handoffs(dsn, claim)
        fake_vision_service.block_order = 7
        with _start_worker(dsn, fake_vision_service, tmp_path, "first-run") as worker:
            _wait_for(fake_vision_service.started.is_set, True, worker)
            assert _progress(claim, receipt) == "reviewing"
            working = _checks(dsn, receipt)
            assert len(working) == 2
            assert all((row["fingerprint"], row["authenticity"], row["vision"]) == ("complete", "complete", "processing")
                       for row in working)
            with _start_worker(dsn, fake_vision_service, tmp_path, "second-runner") as competitor:
                _wait_for(lambda: "worker started" in competitor[1].read_text(encoding="utf-8"), True, worker, competitor)
                fake_vision_service.release.set()
                _wait_for_route(dsn, claim, receipt, worker, competitor)
        handoff, = _handoffs(dsn, claim)
        assert handoff["status"] == "escalated"
        assert handoff["assigned_agent"] is handoff["completed_at"] is None
        ticket = handoff["ticket_id"]
        session = _claim_link(dsn, claim)["session_id"]
        assert not _rows(dsn, "SELECT status FROM public.session_escalation_state WHERE session_id = %s", (session,))
        response = TestClient(app).get(f"/api/v1/dashboard/sessions/{session}/ticket", headers=_auth(1, "agent"))
        assert response.json() == {"ticket_id": ticket}
        staff = _staff_report(ticket, receipt)
        assert (staff["verification_status"], staff["risk_score"]) == ("NEEDS_REVIEW", 0)
        assert "claimed ear tips" in staff["authenticity_summary"]
        for _ in range(2):
            assert _progress_response(claim, receipt) == {
                "receipt_id": receipt, "processing_status": "review_complete", "specialist_review_requested": True,
            }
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
            _wait_for_route(dsn, claim, later, restarted)
        assert len(fake_vision_service.calls(7)) == 2
        assert _checks(dsn, receipt) == results
        assert _handoffs(dsn, claim) == [handoff]
        assert [route["ticket_id"] for route in _routes(dsn, claim)] == [ticket, ticket]
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("""DELETE FROM public.tickets
                           WHERE id IN (SELECT route.ticket_id FROM public.claim_photo_review_routes route
                           JOIN public.claim_photo_receipts receipt ON receipt.id = route.receipt_id
                           WHERE receipt.claim_id = %s)""", (claim[1],))
            cur.execute("DELETE FROM public.conversations WHERE id = "
                        "(SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)", (claim[1],))
            cur.execute("DROP TABLE public.claim_photo_routing_decisions, public.claim_photo_review_routes")
            cur.execute("ALTER TABLE public.claim_photo_receipts DROP COLUMN IF EXISTS review_started_at")
    assert run_seed(verify=True) == seed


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
                _wait_for_route(dsn, second, second_receipt, slow, competitor)
                assert _progress(first, first_receipt) == "reviewing"
                assert len(fake_vision_service.calls(first_order)) == len(fake_vision_service.calls(second_order)) == 1
                released_at = monotonic()
                fake_vision_service.release.set()
                _wait_for(lambda: _checks(dsn, first_receipt)[0]["vision"], "retryable", slow, competitor)
                pending = _checks(dsn, first_receipt)[0]
                assert pending["findings"] is None and pending["vision_completed_at"] is None
                assert _progress(first, first_receipt) == "reviewing"
                _wait_for_route(dsn, first, first_receipt, slow, competitor)
                _, retried_at = fake_vision_service.calls(first_order)
                assert retried_at >= released_at + 2
                assert len(fake_vision_service.calls(second_order)) == 1
                assert len(_handoffs(dsn, first)) == len(_handoffs(dsn, second)) == 1
            finally:
                fake_vision_service.release.set()


@pytest.mark.parametrize(("outcome", "expected_status"), [("flagged", "FLAGGED"), ("verified", "VERIFIED")])
def test_worker_routes_only_human_review_outcomes(test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch,
                                                  outcome, expected_status):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    claim = claims[0]
    order = _claim_link(dsn, claim)["order_id"]
    fake_vision_service.outcomes[order] = outcome
    receipt = _post(claim, _image())["receipt_id"]
    with _start_worker(dsn, fake_vision_service, tmp_path, outcome) as worker:
        _wait_for_route(dsn, claim, receipt, worker)
    route, = _routes(dsn, claim)
    assert route["status"] == expected_status
    expected = {"receipt_id": receipt, "processing_status": "review_complete"}
    if outcome == "flagged":
        handoff, = _handoffs(dsn, claim)
        report = _staff_report(handoff["ticket_id"], receipt)
        assert report["flags"][0]["code"] == "product_conflict"
        expected["specialist_review_requested"] = True
    else:
        assert route["ticket_id"] is route["review_requested_at"] is None
        assert not _handoffs(dsn, claim)
    assert _progress_response(claim, receipt) == expected


def test_worker_rollback_and_restart_after_handoff_write(test_postgres_dsn, claims, fake_vision_service, tmp_path,
                                                         monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    claim = claims[0]
    order = _claim_link(dsn, claim)["order_id"]
    receipt = _post(claim, _image())["receipt_id"]
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("""
                CREATE FUNCTION public.fail_test_photo_route() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM public.pending_handoffs WHERE ticket_id = NEW.ticket_id) THEN
                        RAISE EXCEPTION 'handoff was never written';
                    END IF;
                    RAISE EXCEPTION 'synthetic failure after queuing' USING ERRCODE = '40001';
                END $$;
                CREATE TRIGGER fail_test_photo_route BEFORE INSERT ON public.claim_photo_review_routes
                FOR EACH ROW EXECUTE FUNCTION public.fail_test_photo_route();
            """)
        try:
            with _start_worker(dsn, fake_vision_service, tmp_path, "rollback") as failing:
                _wait_for(lambda: "handoff deferred (SerializationFailure)" in
                          failing[1].read_text(encoding="utf-8"), True, failing)
                assert _progress(claim, receipt) == "reviewing"
                assert not _routes(dsn, claim)
                assert not _handoffs(dsn, claim)
                assert not _rows(dsn, "SELECT id FROM public.tickets WHERE customer_id = %s", (claim[0],))
                assert not _rows(dsn, "SELECT receipt_id FROM public.claim_photo_reports WHERE receipt_id = %s", (receipt,))
        finally:
            with conn:
                cur.execute("DROP TRIGGER fail_test_photo_route ON public.claim_photo_review_routes")
                cur.execute("DROP FUNCTION public.fail_test_photo_route()")
    with _start_worker(dsn, fake_vision_service, tmp_path, "after-rollback") as worker:
        _wait_for_route(dsn, claim, receipt, worker)
    assert len(fake_vision_service.calls(order)) == len(_handoffs(dsn, claim)) == 1


def test_worker_skips_superseded_receipt_and_reuses_already_open_handoff(
    test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch,
):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    claim = claims[0]
    link = _claim_link(dsn, claim)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        ticket = _ticket(cur, claim, with_order=True)
        cur.execute("UPDATE public.pending_handoffs SET completed_at = NULL WHERE ticket_id = %s", (ticket,))
    before = _handoffs(dsn, claim)
    older = _post(claim, _image(color="olive"))["receipt_id"]
    fake_vision_service.block_order = link["order_id"]
    with _start_worker(dsn, fake_vision_service, tmp_path, "superseded") as worker:
        _wait_for(fake_vision_service.started.is_set, True, worker)
        newer = _post(claim, _image(color="navy"))["receipt_id"]
        _wait_for_route(dsn, claim, newer, worker)
        fake_vision_service.release.set()
        _wait_for(lambda: _checks(dsn, older)[0]["vision"], "complete", worker)
        assert _progress(claim, older) == "review_complete"
    route, = _routes(dsn, claim)
    assert (route["receipt"], route["ticket_id"]) == (newer, ticket)
    assert _handoffs(dsn, claim) == before
    assert _progress_response(claim, newer)["specialist_review_requested"] is True
    assert "specialist_review_requested" not in _progress_response(claim, older)
    assert _staff_report(ticket, newer)["verification_status"] == "NEEDS_REVIEW"


def test_late_exact_duplicate_routes_previously_verified_current_receipt(
    test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch,
):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    claim, other, _ = claims
    other_order = _claim_link(dsn, other)["order_id"]
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.payment_records SET status = 'captured' WHERE order_id = %s", (other_order,))
    fake_vision_service.outcomes[_claim_link(dsn, claim)["order_id"]] = "verified"
    image = _image(color="teal")
    receipt = _post(claim, image)["receipt_id"]
    with _start_worker(dsn, fake_vision_service, tmp_path, "late-duplicate") as worker:
        _wait_for_route(dsn, claim, receipt, worker)
        assert _routes(dsn, claim)[0]["status"] == "VERIFIED"
        assert not _handoffs(dsn, claim)
        _post(other, image)
        _wait_for(lambda: _routes(dsn, claim)[0]["status"], "FLAGGED", worker)
        assert _progress_response(claim, receipt)["specialist_review_requested"] is True
    handoff, = _handoffs(dsn, claim)
    report = _staff_report(handoff["ticket_id"], receipt)
    assert report["verification_status"] == "FLAGGED"
    assert report["duplicate_matches"] == [{
        "position": 1, "kind": "exact_reuse", "scope": "different_order", "match_count": 1,
        "minimum_hamming_distance": 0,
    }]


def test_detector_change_requires_current_routing_decision_even_without_new_matches(
    test_postgres_dsn, claims, monkeypatch,
):
    dsn = test_postgres_dsn
    claim = claims[0]
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    receipt = _post(claim, _image())["receipt_id"]
    _run_checks(dsn)
    assert routing.run_batch(dsn, authenticity.configured_detector_identity(), batch_size=8) == (1, 0)
    original, = _routes(dsn, claim)
    assert original["status"] == "VERIFIED" and original["match_count"] == 0
    assert _progress(claim, receipt) == "review_complete"
    assert not _handoffs(dsn, claim)

    monkeypatch.setattr(settings, "claim_authenticity_provider", "external")
    monkeypatch.setattr(settings, "claim_authenticity_external_name", "test-editing-detector")
    monkeypatch.setattr(settings, "claim_authenticity_external_url", "http://127.0.0.1:1")
    for version in ("1", "2"):
        monkeypatch.setattr(settings, "claim_authenticity_external_version", version)
        identity = authenticity.configured_detector_identity()
        fake_result = authenticity.DetectorReport(
            **identity.model_dump(),
            ai_generation=authenticity.Finding(
                status="inconclusive", signal="No generator signal.",
                confidence="unknown", limitations="Synthetic detector.",
            ),
            digital_editing=authenticity.Finding(
                status="signal_observed", signal="Synthetic editing signal.",
                confidence="low", limitations="Synthetic detector.",
            ),
        )
        fake_detector = SimpleNamespace(identity=identity, input_kind="software_tags", detect=lambda _: fake_result)
        assert _progress(claim, receipt) == "reviewing"
        assert authenticity.run_batch(dsn, fake_detector, require_fingerprints=True).completed == 1
        # All required checks exist, but reads cannot replace the worker's routing decision.
        before = _routes(dsn, claim)
        for _ in range(2):
            assert _progress(claim, receipt) == "reviewing"
        assert _routes(dsn, claim) == before
        assert routing.run_batch(dsn, identity, batch_size=8) == (1, 0)
        current, = _routes(dsn, claim)
        handoff, = _handoffs(dsn, claim)
        assert current["match_count"] == original["match_count"]
        assert current["inputs_digest"] != before[0]["inputs_digest"]
        assert current["status"] == "NEEDS_REVIEW"
        assert _progress_response(claim, receipt) == {
            "receipt_id": receipt, "processing_status": "review_complete", "specialist_review_requested": True,
        }
        report = _staff_report(handoff["ticket_id"], receipt)
        assert report["risk_score"] == 5
        assert report["source_versions"]["authenticity"] == identity.model_dump()
        assert routing.run_batch(dsn, identity, batch_size=8) == (0, 0)
        assert _routes(dsn, claim) == [current]
        if version == "1":
            first_handoff = handoff
        assert _handoffs(dsn, claim) == [first_handoff]

    # A worker still on A cannot overwrite B's committed completion during a rolling upgrade.
    assert routing.run_batch(dsn, authenticity.LocalMetadataDetector.identity, batch_size=8) == (0, 0)
    assert _progress(claim, receipt) == "review_complete"
    assert _handoffs(dsn, claim) == [first_handoff]


def test_ambiguous_open_tickets_get_separate_claim_linked_handoff(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    claim = claims[0]
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        legacy_tickets = [_ticket(cur, claim, with_order=True) for _ in range(2)]
        cur.execute("UPDATE public.pending_handoffs SET completed_at = NULL WHERE ticket_id = ANY(%s)", (legacy_tickets,))
    original_tickets = _rows(dsn, "SELECT * FROM public.tickets WHERE id = ANY(%s) ORDER BY id", (legacy_tickets,))
    original_handoffs = _handoffs(dsn, claim)
    receipt = _post(claim, _image())["receipt_id"]
    _run_checks(dsn, issue="inconclusive")
    identity = authenticity.configured_detector_identity()
    assert routing.run_batch(dsn, identity, batch_size=8) == (1, 0)
    route, = _routes(dsn, claim)
    ticket_id = route["ticket_id"]
    assert ticket_id not in legacy_tickets
    assert _staff_report(ticket_id, receipt)["verification_status"] == "NEEDS_REVIEW"
    assert _rows(dsn, "SELECT * FROM public.tickets WHERE id = ANY(%s) ORDER BY id", (legacy_tickets,)) == original_tickets
    handoffs = _handoffs(dsn, claim)
    assert [row for row in handoffs if row["ticket_id"] in legacy_tickets] == original_handoffs
    assert [row["ticket_id"] for row in handoffs if row["ticket_id"] not in legacy_tickets] == [ticket_id]
    for legacy in legacy_tickets:
        response = TestClient(app).get(
            f"/api/v1/tickets/{legacy}/photo-receipts/{receipt}/report", headers=_auth(1, "agent"),
        )
        assert response.status_code == 404
    assert routing.run_batch(dsn, identity, batch_size=8) == (0, 0)

    # A real rescore still selects the explicit claim handoff over the two legacy links.
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.claim_photo_vision_checks SET model_id = 'updated-model' WHERE receipt_id = %s",
                    (receipt,))
    assert _progress(claim, receipt) == "reviewing"
    assert routing.run_batch(dsn, identity, batch_size=8) == (1, 0)
    current, = _routes(dsn, claim)
    assert current["ticket_id"] == ticket_id and current["inputs_digest"] != route["inputs_digest"]
    assert _progress(claim, receipt) == "review_complete"
    assert _handoffs(dsn, claim) == handoffs
    assert routing.run_batch(dsn, identity, batch_size=8) == (0, 0)


def test_dinov3_worker_from_upload_to_private_report(
    test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch,
):
    if not settings.claim_dinov3_model_path:
        pytest.skip("Set CLAIM_DINOV3_MODEL_PATH for real inference.")
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "dinov3")
    claim = claims[0]
    order = _claim_link(dsn, claim)["order_id"]
    fake_vision_service.outcomes[order] = "flagged"
    photos = [_image("JPEG", size=(520, 410)), _image("PNG", size=(240, 200), color="blue")]
    dataset = os.environ.get("TEST_CLAIM_PHOTO_DATASET")
    if dataset:
        import csv
        from itertools import islice

        manifest = Path(__file__).resolve().parents[1] / "benchmarks" / "detectra_v3_claims.csv"
        with manifest.open(encoding="utf8") as stream:
            photos = [(Path(dataset) / row["label"] / row["dataset_path"]).read_bytes()
                      for row in islice(csv.DictReader(stream), 3)] + photos[1:]
    receipt = _post(claim, *photos)["receipt_id"]
    with _start_worker(dsn, fake_vision_service, tmp_path, "dino", detector="dinov3") as worker:
        # Include cold ONNX startup and all views of four uploads on a CPU-only worker.
        _wait_for_route(dsn, claim, receipt, worker, timeout=120)
    handoff, = _handoffs(dsn, claim)
    report = _staff_report(handoff["ticket_id"], receipt, role="admin")
    findings = [photo["authenticity_findings"] for photo in report["photos"]]
    assert len(findings) == len(photos)
    for finding in findings:
        assert finding["ai_generation"]["detector"] == "dinov3_metadata"
        assert 1 <= finding["ai_generation"]["generation_score"] <= 10
    for finding in findings[:-1]:
        assert 1 <= finding["digital_editing"]["native_patch_score"] <= 10
    assert "native_patch_score" not in findings[-1]["digital_editing"]
    if dataset:
        assert [f["ai_generation"]["generation_score"] for f in findings[:-1]] == [1.5, 10.0, 7.1]
        assert [f["digital_editing"]["native_patch_score"] for f in findings[:-1]] == [1.8, 9.7, 9.3]
    assert report["verification_status"] == "FLAGGED"
    assert _progress_response(claim, receipt)["specialist_review_requested"]
    assert TestClient(app).get(_status_path(claim, receipt), headers=_auth(claims[1][0])).status_code == 404
    assert len(fake_vision_service.calls(order)) == 1
