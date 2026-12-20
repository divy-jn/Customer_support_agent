"""Exercise poll signals, queue isolation and recovery without a model provider."""

from contextlib import closing
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import psycopg2
import pytest

from app import claim_photo_authenticity as authenticity, claim_photo_routing as routing
from app import claim_photo_worker, worker_monitor
from app.config import settings
from app.main import app
from tests.test_claim_photo_report import _run_checks
from tests.test_claim_photo_worker import _post, _routes, _start_worker, _wait_for, fake_vision_service
from tests.test_claim_photos import _auth, _image, _row, claims


def test_admin_only_and_unavailable_storage(monkeypatch):
    client = TestClient(app)
    path = "/api/v1/admin/workers"
    monkeypatch.setattr(settings, "database_dsn", "postgresql://127.0.0.1:9/unreachable")
    assert client.get(path).status_code == 401
    for role in ("customer", "agent"):
        assert client.get(path, headers=_auth(1, role)).status_code in (401, 403)
    response = client.get(path, headers=_auth(1, "admin"))
    assert response.status_code == 503
    assert "unreachable" not in response.text


def test_batch_outage_backs_off_and_resets_without_blocking_shutdown(monkeypatch):
    stop = Event()
    waits = []

    def wait(delay):
        waits.append(delay)
        if len(waits) == 4:
            stop.set()

    monkeypatch.setattr(stop, "wait", wait)
    batch = Mock(side_effect=[psycopg2.OperationalError()] * 3 + [SimpleNamespace(completed=0, failed=0)])
    connect = Mock(side_effect=psycopg2.OperationalError())
    monkeypatch.setattr(psycopg2, "connect", connect)
    claim_photo_worker._poll("credit", batch, stop, 10, "unused")
    assert waits == [20, 40, 60, 10]
    assert connect.call_count == 1


@pytest.mark.requires_postgres
def test_admin_poll_ages_and_rate_limited_writes(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    client = TestClient(app)

    def read_poll():
        response = client.get("/api/v1/admin/workers", headers=_auth(1, "admin"))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert set(response.json()) == {"polls", "queues", "photos"}
        return next(p for p in response.json()["polls"] if p["lane"] == "credit")

    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("DELETE FROM public.claim_worker_heartbeats WHERE lane = 'credit' RETURNING polled_at")
            previous = cur.fetchone()
        try:
            assert read_poll() == {"lane": "credit", "age_seconds": None, "state": "missing"}
            beat = worker_monitor.Heartbeat(dsn, "credit")
            beat.record()
            assert read_poll()["state"] == "recent"
            with conn:
                cur.execute("""UPDATE public.claim_worker_heartbeats SET polled_at = now() - interval '4 minutes'
                               WHERE lane = 'credit'""")
            beat.record()
            assert read_poll()["state"] == "stale"
            worker_monitor.Heartbeat(dsn, "credit").record()
            assert read_poll()["state"] == "recent"
        finally:
            with conn:
                cur.execute("DELETE FROM public.claim_worker_heartbeats WHERE lane = 'credit'")
                if previous:
                    cur.execute("INSERT INTO public.claim_worker_heartbeats VALUES ('credit', %s)", previous)


@pytest.mark.requires_postgres
def test_routing_failure_yields_first_slot_and_survives_restart(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    first, second, _ = claims
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("UPDATE public.payment_records SET status = 'captured' WHERE customer_id = %s", (second[0],))
        receipt = _post(first, _image(color="blue"))["receipt_id"]
        _post(second, _image(color="pink"))
        _run_checks(dsn)

        def batch():
            return routing.run_batch(dsn, authenticity.configured_detector_identity(), batch_size=1, retry_delay=60)

        with monkeypatch.context() as patch:
            patch.setattr(routing, "_route_claim", Mock(side_effect=psycopg2.IntegrityError()))
            assert batch() == (0, 1)
        assert batch() == (1, 0)
        assert _routes(dsn, second) and not _routes(dsn, first)
        assert batch() == (0, 0)
        assert worker_monitor.snapshot()["photos"]["routing_retries"] == 1
        with conn:
            cur.execute("UPDATE public.claim_photo_receipts SET routing_next_attempt_at = now() WHERE id = %s",
                        (receipt,))
        assert batch() == (1, 0)
        assert batch() == (0, 0)
        assert len(_routes(dsn, first)) == 1
        assert worker_monitor.snapshot()["photos"]["pending"] == 0
        assert _row(cur, "SELECT routing_attempts, routing_next_attempt_at FROM public.claim_photo_receipts WHERE id = %s",
                    (receipt,)) == (0, None)


@pytest.mark.requires_postgres
def test_idle_worker_restart_reports_all_photo_lanes(test_postgres_dsn, claims, fake_vision_service, tmp_path, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    monkeypatch.setattr(settings, "claim_photo_worker_vision_concurrency", 2)

    def states():
        return {p["lane"]: p["state"] for p in worker_monitor.snapshot()["polls"] if p["lane"] != "refund"}

    lanes = {"fingerprint", "authenticity", "routing", "credit", "vision-1", "vision-2"}
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("""INSERT INTO public.claim_worker_heartbeats (lane, polled_at)
                           SELECT unnest(%s::text[]), now() - interval '5 minutes'
                           ON CONFLICT (lane) DO UPDATE SET polled_at = excluded.polled_at""", (list(lanes),))
        assert states() == dict.fromkeys(lanes, "stale")
        with _start_worker(dsn, fake_vision_service, tmp_path, "idle-restart") as worker:
            _wait_for(states, dict.fromkeys(lanes, "recent"), worker, timeout=75)
