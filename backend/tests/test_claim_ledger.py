"""End-to-end demo settlement with the project's disposable database fixtures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import uuid4

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app import claim_credit_issuance, claim_refund_reconciliation
from app.config import settings
from app.main import app
from tests.test_claim_photos import _auth, claims
from tests.test_claim_refund_reconciliation import _accept, _tasks, _financial_state
from tests.test_claim_resolution_offer import _get, basket

pytestmark = pytest.mark.requires_postgres


def history(claim, owner=None):
    return TestClient(app).get(f"/api/v1/claims/{claim[1]}/resolution-history", headers=_auth(owner or claim[0]))


def settle(ticket, acceptance, role="agent"):
    return TestClient(app).post(
        f"/api/v1/tickets/{ticket}/simulate-refund",
        headers=_auth(7, role), json={"acceptance_id": acceptance},
    )


def update(dsn, order, statement):
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(statement, (order,))


def test_refund_retry_is_atomic_and_owner_scoped(basket, test_postgres_dsn, monkeypatch):
    dsn, order = test_postgres_dsn, basket[0]
    update(dsn, order, "UPDATE payment_records SET transaction_reference = 'DEMO-D' || id WHERE order_id = %s")
    claim, _, _, accepted = _accept(dsn, basket)
    key = accepted["acceptance_id"]
    assert history(claim, basket[-1][0]).status_code == 404
    assert [e["status"] for e in history(claim).json()] == ["choice_recorded"]
    assert claim_refund_reconciliation.run_batch(dsn) == 1
    ticket = _tasks(dsn, claim)[0]["id"]
    before = _financial_state(dsn, order)
    monkeypatch.setattr(settings, "demo_refund_simulation", False)
    assert settle(ticket, key).status_code == 404
    monkeypatch.setattr(settings, "demo_refund_simulation", True)
    def staff_receipt():
        data = {"id": ticket, "subject": claim_refund_reconciliation.SUBJECT, "description": ""}
        claim_refund_reconciliation.add_staff_details([data])
        return data

    pending = staff_receipt()
    assert pending["demo_refund"] and "simulated_refund_at" not in pending
    assert pending["refund_reconciliation"]["acceptance_id"] == key
    assert settle(ticket, key, "customer").status_code == 401
    assert settle(ticket, str(uuid4())).status_code == 409
    assert _financial_state(dsn, order) == before
    update(dsn, order, "UPDATE payment_records SET amount = 1 WHERE order_id = %s")
    assert settle(ticket, key).status_code == 409
    update(dsn, order, "UPDATE payment_records SET amount = 1100.75 WHERE order_id = %s")
    with ThreadPoolExecutor(3) as pool:
        receipts = list(pool.map(lambda _: settle(ticket, key), range(3)))
    assert all(r.status_code == 200 for r in receipts), [r.text for r in receipts]
    assert all(r.json() == receipts[0].json() for r in receipts)
    assert receipts[0].json()["amount_inr"] == "400.50"
    after = _financial_state(dsn, order)
    assert after[:2] == before[:2] and len(after[2]) == len(after[3]) == 1
    directory = "/api/v1/me/resolutions"
    client = TestClient(app)
    listed = client.get(directory, headers=_auth(claim[0])).json()["items"]
    assert len(listed) == 1 and listed[0]["claim_id"] == str(claim[1])
    assert listed[0]["amount_inr"] == "400.50" and "confirmation_reference" not in listed[0]["option"]
    assert client.get(directory, headers=_auth(basket[-1][0])).json()["items"] == []
    events = history(claim)
    assert "no-store" in events.headers["cache-control"]
    assert [e["status"] for e in events.json()] == ["choice_recorded", "refund_queued", "refund_settled"]
    assert "Demo refund settled" in _get(claim).json()["message"]
    assert staff_receipt()["simulated_refund_at"]


def test_ticket_closure_does_not_settle_a_refund(basket, test_postgres_dsn, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "demo_refund_simulation", True)
    claim, _, _, accepted = _accept(dsn, basket)
    assert claim_refund_reconciliation.run_batch(dsn) == 1
    ticket = _tasks(dsn, claim)[0]["id"]
    assert settle(ticket, accepted["acceptance_id"]).status_code == 409  # non-demo payment
    update(dsn, ticket, "UPDATE tickets SET status = 'closed' WHERE id = %s")
    assert history(claim).json()[-1]["status"] == "refund_queued"


def test_credit_history_tracks_issue_and_expiry(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, _, _, _ = _accept(dsn, basket, option=1)
    assert claim_credit_issuance.run_batch(dsn).completed == 1
    assert claim_credit_issuance.run_batch(dsn).completed == 0
    events = history(claim).json()
    assert [e["status"] for e in events] == ["choice_recorded", "credit_issued"]
    assert events[-1]["expires_at"] and events[-1]["amount_inr"] == "400.50"
