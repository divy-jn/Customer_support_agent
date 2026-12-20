"""Exercise confirmed refund reconciliation against disposable PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from threading import Barrier
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg2
import pytest
from fastapi.testclient import TestClient
from postgrest import SyncPostgrestClient

from app import claim_refund_reconciliation as queue, tools, worker_monitor
from app.main import app
from tests.test_claim_photos import _auth, _row, claims
from tests.test_claim_photo_verification import _rows
from tests.test_claim_resolution_offer import _claim, _confirm, _get, _ref, _verified, basket

pytestmark = pytest.mark.requires_postgres
RECORDED = "We recorded your choice of a refund to your original payment method."
QUEUED = "Your refund request is queued for specialist review."


def _accept(dsn, basket, *, option=0):
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    offer = _get(claim)
    assert offer.status_code == 200
    reference = _ref(offer.json(), option)
    key = uuid4()
    response = _confirm(claim, reference, key=key)
    assert response.status_code == 200, response.text
    return claim, reference, key, response.json()


def _tasks(dsn, claim):
    return _rows(
        dsn,
        """SELECT ticket.id, ticket.status, accepted.acceptance->>'acceptance_id' AS acceptance_id
           FROM public.tickets ticket
           LEFT JOIN public.claim_resolution_acceptances accepted ON accepted.refund_reconciliation_ticket_id = ticket.id
           WHERE ticket.customer_id = %s AND ticket.subject = %s""",
        (claim[0], queue.SUBJECT),
    )


def _financial_state(dsn, order):
    return [
        _rows(dsn, "SELECT * FROM public.orders WHERE id = %s", (order,)),
        _rows(dsn, "SELECT * FROM public.payment_records WHERE order_id = %s", (order,)),
        _rows(dsn, "SELECT * FROM public.payment_compensation_records WHERE order_id = %s", (order,)),
        _rows(dsn, "SELECT * FROM public.payment_compensation_allocations WHERE order_id = %s", (order,)),
        _rows(
            dsn,
            """SELECT claim_id, payment_reference, terms_digest, amount_inr, line_amounts, acceptance, issued_credit_reference
               FROM public.claim_resolution_acceptances WHERE order_id = %s""",
            (order,),
        ),
    ]


def test_new_confirmation_and_concurrent_workers_keep_one_task_and_replay(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, reference, key, accepted = _accept(dsn, basket)
    assert accepted["message"] == RECORDED
    assert _get(claim).json() == accepted
    assert _get(claim, headers=_auth(basket[-1][0])).status_code == 404
    assert _confirm(claim, reference, key=key, headers=_auth(basket[-1][0])).status_code == 404
    assert _tasks(dsn, claim) == []
    before = _financial_state(dsn, basket[0])
    barrier = Barrier(6)

    def retry_confirmation():
        barrier.wait(timeout=5)
        response = _confirm(claim, reference, key=key)
        return response.status_code, response.json()

    def queue_choice():
        barrier.wait(timeout=5)
        return queue.run_batch(dsn)

    with ThreadPoolExecutor(max_workers=6) as executor:
        retries = [executor.submit(retry_confirmation) for _ in range(3)]
        workers = [executor.submit(queue_choice) for _ in range(3)]
        assert [retry.result(timeout=15) for retry in retries] == [(200, accepted)] * 3
        assert sum(worker.result(timeout=15) for worker in workers) == 1

    [task] = _tasks(dsn, claim)
    assert (task["status"], task["acceptance_id"]) == ("escalated", accepted["acceptance_id"])
    assert _get(claim).json() == {**accepted, "message": QUEUED}
    assert _get(claim, headers=_auth(basket[-1][0])).status_code == 404
    assert _confirm(claim, reference, key=key).json() == accepted
    repeat = _confirm(claim, reference)
    assert repeat.status_code == 409 and repeat.json()["acceptance"] == accepted
    assert _financial_state(dsn, basket[0]) == before


@pytest.mark.asyncio
async def test_link_write_failure_rolls_back_ticket_and_worker_restart_recovers(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, _, _, accepted = _accept(dsn, basket)
    before = _financial_state(dsn, basket[0])
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute(
                """CREATE FUNCTION public.test_refund_link_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                   BEGIN RAISE EXCEPTION 'test refund ticket link failure'; END; $$"""
            )
            cur.execute(
                """CREATE TRIGGER test_refund_link_failure BEFORE UPDATE OF refund_reconciliation_ticket_id
                   ON public.claim_resolution_acceptances FOR EACH ROW
                   WHEN (NEW.claim_id = %s::uuid) EXECUTE FUNCTION public.test_refund_link_failure()""",
                (claim[1],),
            )
        try:
            async with queue.refund_reconciliation_worker():
                for _ in range(100):
                    with conn:
                        delayed, = _row(
                            cur,
                            """SELECT refund_reconciliation_next_attempt_at > now()
                               FROM public.claim_resolution_acceptances WHERE claim_id = %s""",
                            (claim[1],),
                        )
                    if delayed:
                        break
                    await asyncio.sleep(0.03)
                assert delayed
            assert worker_monitor.snapshot()["queues"]["refund"] == {
                "pending": 1, "deferred": 1, "max_attempts": 1, "overdue_seconds": 0,
            }
            assert queue.run_batch(dsn) == 0
            with conn:
                cur.execute("""UPDATE public.claim_resolution_acceptances
                               SET refund_reconciliation_next_attempt_at = now() WHERE claim_id = %s""", (claim[1],))
            assert queue.run_batch(dsn) == 0
            with conn:
                assert _row(cur, """SELECT refund_reconciliation_attempts,
                                           refund_reconciliation_next_attempt_at > now() + interval '50 seconds'
                                    FROM public.claim_resolution_acceptances WHERE claim_id = %s""",
                            (claim[1],)) == (2, True)
            assert _tasks(dsn, claim) == []
            assert _get(claim).json() == accepted
            assert _financial_state(dsn, basket[0]) == before
        finally:
            with conn:
                cur.execute("DROP TRIGGER test_refund_link_failure ON public.claim_resolution_acceptances")
                cur.execute("DROP FUNCTION public.test_refund_link_failure()")
        with conn:
            cur.execute(
                """UPDATE public.claim_resolution_acceptances
                   SET refund_reconciliation_next_attempt_at = now() WHERE claim_id = %s""",
                (claim[1],),
            )

    async with queue.refund_reconciliation_worker():
        for _ in range(100):
            if _tasks(dsn, claim):
                break
            await asyncio.sleep(0.03)
        [task] = _tasks(dsn, claim)
        assert (task["status"], task["acceptance_id"]) == ("escalated", accepted["acceptance_id"])
    assert _get(claim).json() == {**accepted, "message": QUEUED}
    assert queue.run_batch(dsn) == 0
    assert _financial_state(dsn, basket[0]) == before


def test_store_credit_acceptance_never_creates_a_refund_ticket(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, _, _, accepted = _accept(dsn, basket, option=1)
    before = _financial_state(dsn, basket[0])
    assert queue.run_batch(dsn) == 0
    assert _tasks(dsn, claim) == []
    assert _get(claim).json() == accepted
    assert _financial_state(dsn, basket[0]) == before


def test_staff_finds_refund_in_normal_queue_and_closure_survives_reprocessing(
    basket, test_postgres_dsn, monkeypatch,
):
    url = os.environ.get("TEST_REFUND_POSTGREST_URL")
    token = os.environ.get("TEST_REFUND_POSTGREST_SERVICE_KEY")
    if not url or urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"} or not token:
        pytest.skip("Configure local PostgREST for the staff queue integration test.")
    dsn = test_postgres_dsn
    claim, _, _, accepted = _accept(dsn, basket)
    assert queue.run_batch(dsn) == 1
    before = _financial_state(dsn, basket[0])
    [task] = _tasks(dsn, claim)
    ticket_id = task["id"]
    agent = _auth("agent", role="agent")
    client = TestClient(app)

    with SyncPostgrestClient(url, headers={"Authorization": f"Bearer {token}"}) as postgrest:
        monkeypatch.setattr(tools, "supabase", postgrest)
        listing = client.get("/api/v1/tickets?status=escalated", headers=agent)
        assert listing.status_code == 200, listing.text
        [item] = [ticket for ticket in listing.json() if ticket["id"] == ticket_id]
        [payment] = _rows(
            dsn, "SELECT id, transaction_reference FROM public.payment_records WHERE order_id = %s", (basket[0],),
        )
        assert item["refund_reconciliation"] == {
            "acceptance_id": accepted["acceptance_id"], "claim_id": claim[1],
            "payment_id": payment["id"], "payment_reference": payment["transaction_reference"],
            "amount_inr": accepted["amount_inr"],
            "line_amounts": {str(basket[1]): accepted["amount_inr"]}, "items": accepted["items"],
        }
        path = f"/api/v1/tickets/{ticket_id}"
        assert client.get(path, headers=agent).json()["refund_reconciliation"] == item["refund_reconciliation"]
        assert "refund_reconciliation" not in client.get(path, headers=_auth(claim[0])).json()
        assert client.get(path, headers=_auth(basket[-1][0])).status_code == 403
        assert client.get("/api/v1/tickets", headers=_auth(claim[0])).status_code == 401
        closed = client.patch(
            path, headers={**agent, "X-Client-Request-Id": str(uuid4())}, json={"status": "closed"},
        )
        assert closed.status_code == 200, closed.text

    closed_state = _rows(dsn, "SELECT closed_at FROM public.tickets WHERE id = %s", (ticket_id,))
    assert closed_state[0]["closed_at"] is not None
    assert queue.run_batch(dsn) == 0
    assert _tasks(dsn, claim) == [{"id": ticket_id, "status": "closed", "acceptance_id": accepted["acceptance_id"]}]
    assert _rows(dsn, "SELECT closed_at FROM public.tickets WHERE id = %s", (ticket_id,)) == closed_state
    assert _get(claim).json()["message"] == "Your refund request was queued for specialist review."
    assert _financial_state(dsn, basket[0]) == before
