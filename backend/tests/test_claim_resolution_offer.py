"""Exercise the owner-scoped resolution offer against a disposable PostgreSQL ledger."""

from contextlib import closing
import os
from uuid import uuid4

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app import claim_photo_authenticity as authenticity, claim_photo_routing as routing
from app.config import settings
from app.main import app
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photo_report import _receipt, _run_checks, _staff_report
from tests.test_claim_photo_verification import _image_data, _rows
from tests.test_claim_photos import _auth, _completed_claim, _row, _upload, claims
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner

pytestmark = pytest.mark.requires_postgres


@pytest.fixture
def basket(claims, test_postgres_dsn, monkeypatch):
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    d07, d19, _ = claims
    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
        order, first, product = _row(
            cur,
            """SELECT o.id, i.id, i.product_id
               FROM public.order_triage_claims claim
               JOIN public.orders o ON o.id = claim.order_id
               JOIN public.order_items i ON i.order_id = o.id
               WHERE claim.id = %s""",
            (d07[1],),
        )
        cur.execute("UPDATE public.products SET in_box_accessories = ARRAY['Ear tips'] WHERE id = %s", (product,))
        cur.execute("UPDATE public.order_items SET quantity = 3, unit_price_inr = 200.25 WHERE id = %s", (first,))
        second, = _row(
            cur, """INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
                    VALUES (%s, 2, %s, 1, 500) RETURNING id""", (order, product),
        )
        cur.execute(
            """UPDATE public.payment_records
               SET amount = 1100.75, payment_method = 'Card', compensation_history_complete = true
               WHERE order_id = %s""",
            (order,),
        )
    return order, first, second, product, d07, d19


def _claim(dsn, basket, *, issue="wrong_item", accessory=None, quantity=2):
    order, first, *_ = basket
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        claim = _completed_claim(cur, order, issue=issue, accessory=accessory)
        cur.execute(
            """UPDATE public.order_triage_claims
               SET selected_lines = jsonb_set(selected_lines, '{0,quantity}', to_jsonb(%s::int))
               WHERE id = %s AND (selected_lines->0->>'line_id')::bigint = %s""",
            (quantity, claim[1], first),
        )
    return claim


def _get(claim, *, headers=None):
    return TestClient(app).get(
        f"/api/v1/claims/{claim[1]}/resolution-offer", headers=_auth(claim[0]) if headers is None else headers,
    )


def _route(dsn):
    assert routing.run_batch(dsn, authenticity.configured_detector_identity(), batch_size=16) == (1, 0)


def _verified(dsn, claim):
    receipt = _upload(claim, _image_data())
    assert receipt.status_code == 200, receipt.text
    _run_checks(dsn)
    _route(dsn)
    return receipt.json()["receipt_id"]


def _event(cur, order, kind, amount, allocations=(), *, state="settled"):
    reference = str(uuid4())
    cur.execute(
        """INSERT INTO public.payment_compensation_records
           (compensation_reference, order_id, kind, state, amount_inr) VALUES (%s, %s, %s, %s, %s)""",
        (reference, order, kind, state, amount),
    )
    cur.executemany(
        """INSERT INTO public.payment_compensation_allocations
           (compensation_reference, order_id, order_item_id, amount_inr) VALUES (%s, %s, %s, %s)""",
        [(reference, order, line, part) for line, part in allocations],
    )
    return reference


def test_verified_wrong_item_uses_snapshot_price_and_reads_have_no_side_effects(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, first, _, product, *_ = basket
    claim = _claim(dsn, basket)
    receipt = _verified(dsn, claim)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.products SET price = 9999 WHERE id = %s", (product,))

    def state():
        return [
            _rows(dsn, query, params)
            for query, params in (
                ("SELECT * FROM public.orders WHERE id = %s", (order,)),
                ("SELECT * FROM public.payment_records WHERE order_id = %s", (order,)),
                ("SELECT * FROM public.payment_compensation_records WHERE order_id = %s", (order,)),
                ("SELECT * FROM public.payment_compensation_allocations WHERE order_id = %s", (order,)),
                ("SELECT * FROM public.idempotency_records WHERE customer_id = %s", (claim[0],)),
                ("SELECT * FROM public.tickets WHERE customer_id = %s", (claim[0],)),
                ("SELECT * FROM public.claim_photo_routing_decisions WHERE receipt_id = %s", (receipt,)),
            )
        ]

    before = state()
    response = _get(claim)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    assert body == {
        "status": "offer_available", "claim_id": claim[1], "receipt_id": receipt, "policy_version": "demo-retail-v1",
        "currency": "INR", "items": [{"line_id": first, "name": "Test headphones", "quantity": 2, "unit_price_inr": "200.25"}],
        "amount_inr": "400.50",
        "options": [
            {"type": "original_payment_method", "amount_inr": "400.50", "payment_method": "Card",
             "estimated_business_days": [5, 7], "timing_from": "approval"},
            {"type": "optional_store_credit", "amount_inr": "400.50",
             "valid_calendar_months": 12, "validity_from": "issuance"},
        ],
        "confirmation_required": True,
        "message": "This is a resolution offer. Your confirmation is required before it can proceed.",
    }
    assert _get(claim).json() == _get(claim).json() == body
    assert state() == before


def test_prior_refund_and_credit_are_applied_once_by_allocation(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, first, second, *_ = basket
    claim = _claim(dsn, basket, quantity=3)
    _verified(dsn, claim)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        refund = _event(cur, order, "source_refund", 450, [(first, 50), (second, 400)])
        _event(cur, order, "store_credit", 100, [(first, 100)])
        _event(cur, order, "source_refund", 400, state="voided")
        cur.execute("SAVEPOINT duplicate_reference")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cur.execute(
                """INSERT INTO public.payment_compensation_records
                   (compensation_reference, order_id, kind, state, amount_inr)
                   VALUES (%s, %s, 'store_credit', 'settled', 450)""",
                (refund, order),
            )
        cur.execute("ROLLBACK TO SAVEPOINT duplicate_reference")
    result = _get(claim).json()
    assert result["status"] == "offer_available" and result["amount_inr"] == "450.75"
    assert {option["amount_inr"] for option in result["options"]} == {"450.75"}

    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        _event(cur, order, "store_credit", "450.75", [(first, "450.75")])
    assert _get(claim).json()["status"] == "no_offer"


@pytest.mark.parametrize("problem", ["unknown_history", "unallocated", "pending", "partial_units", "overallocated"])
def test_indeterminate_compensation_requires_review(basket, test_postgres_dsn, problem):
    dsn = test_postgres_dsn
    order, first, _, *_ = basket
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        if problem == "unknown_history":
            cur.execute("UPDATE public.payment_records SET compensation_history_complete = false WHERE order_id = %s", (order,))
        elif problem == "unallocated":
            _event(cur, order, "source_refund", 100)
        elif problem == "pending":
            _event(cur, order, "source_refund", 100, [(first, 100)], state="pending")
        elif problem == "partial_units":
            _event(cur, order, "store_credit", 100, [(first, 100)])
        else:
            _event(cur, order, "source_refund", 700, [(first, 700)])
    body = _get(claim).json()
    assert body["status"] == "review_required" and body["next_step"] == "specialist_review"
    assert "prior refunds or credits" in body["message"]
    assert "amount_inr" not in body and "options" not in body


def test_verified_unpriced_accessory_gets_no_product_price(basket, test_postgres_dsn):
    claim = _claim(test_postgres_dsn, basket, issue="missing_contents", accessory="Ear tips")
    _verified(test_postgres_dsn, claim)
    body = _get(claim).json()
    assert body["status"] == "review_required" and "missing accessory" in body["message"]
    assert "amount_inr" not in body and "options" not in body


def test_verified_damage_still_requires_staff_assessment(basket, test_postgres_dsn):
    claim = _claim(test_postgres_dsn, basket, issue="damaged_or_defective")
    _verified(test_postgres_dsn, claim)
    body = _get(claim).json()
    assert body["status"] == "review_required" and body["next_step"] == "specialist_review"
    assert "assess the affected items" in body["message"]
    assert "amount_inr" not in body


def test_d07_inconclusive_accessory_and_d19_pending_payment(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    *_, d07, d19 = basket
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.order_triage_claims SET issue = 'missing_contents',
               selected_lines = jsonb_set(selected_lines, '{0,accessory}', '"Ear tips"')
               WHERE id = %s""",
            (d07[1],),
        )
    assert _upload(d07, _image_data()).status_code == 200
    _run_checks(dsn, issue="inconclusive", issue_observation="The ear tips are outside the frame.")
    _route(dsn)
    reviewed = _get(d07).json()
    assert reviewed["status"] == "review_required" and reviewed["next_step"] == "specialist_review"
    assert "review the photos" in reviewed["message"] and "options" not in reviewed
    pending = _get(d19).json()
    assert pending["status"] == "review_required" and pending["next_step"] == "specialist_review"
    assert "payment is still pending" in pending["message"] and "options" not in pending


def test_offer_requires_current_durable_decision_and_follows_rescore(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim = _claim(dsn, basket)
    assert _get(claim).json()["status"] == "awaiting_verification"
    ticket, receipt = _receipt(dsn, claim, _image_data())
    _run_checks(dsn)
    assert _staff_report(ticket, receipt)["verification_status"] == "VERIFIED"
    assert _get(claim).json()["status"] == "awaiting_verification"
    _route(dsn)
    assert _get(claim).json()["status"] == "offer_available"

    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.claim_photo_vision_checks
               SET findings = jsonb_set(findings, '{reported_issue,status}', '"inconclusive"')
               WHERE receipt_id = %s""",
            (receipt,),
        )
    assert _get(claim).json()["status"] == "awaiting_verification"
    _route(dsn)
    assert _get(claim).json()["status"] == "review_required"
    assert {row["verification_status"] for row in _rows(
        dsn, "SELECT verification_status FROM public.claim_photo_routing_decisions WHERE receipt_id = %s", (receipt,),
    )} == {"VERIFIED", "NEEDS_REVIEW"}


def test_new_receipt_supersedes_verified_receipt_and_owner_is_required(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim = _claim(dsn, basket)
    *_, d19 = basket
    first = _verified(dsn, claim)
    assert _get(claim).json()["receipt_id"] == first
    assert _get(claim, headers=_auth(d19[0])).status_code == 404
    assert _get((claim[0], uuid4())).json() == _get(claim, headers=_auth(d19[0])).json()
    assert _get(claim, headers={}).status_code == 401
    assert _get(claim, headers=_auth(claim[0], "agent")).status_code == 403

    newer = _upload(claim, _image_data(inverted=True))
    assert newer.status_code == 200, newer.text
    assert newer.json()["receipt_id"] != first
    body = _get(claim).json()
    assert body["status"] == "awaiting_verification" and "amount_inr" not in body
    _run_checks(dsn)
    _route(dsn)
    assert _get(claim).json()["receipt_id"] == newer.json()["receipt_id"]


def test_additive_ledger_schema_preserves_seed_and_real_d07_d19_cases(monkeypatch):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in for the additive offer migration test.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")

    baseline, marker, _ = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8").partition("-- BEGIN CLAIM RESOLUTION OFFERS")
    assert marker
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
        assert _row(cur, "SELECT to_regclass('public.payment_compensation_records')") == (None,)
        cur.execute(baseline)
    seed = run_seed()
    assert rebuild_main(["--add-claim-resolution-offers"]) == 0
    assert rebuild_main(["--add-claim-resolution-offers"]) == 0
    assert run_seed(verify=True) == seed
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        assert _row(cur, "SELECT count(*) FROM public.payment_records WHERE compensation_history_complete") == (0,)
        d07 = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
        d19 = _completed_claim(cur, 19)
    try:
        assert _upload(d07, _image_data()).status_code == 200
        _run_checks(dsn, issue="inconclusive", issue_observation="The ear tips are outside the frame.")
        _route(dsn)
        assert "review the photos" in _get(d07).json()["message"]
        assert "payment is still pending" in _get(d19).json()["message"]
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute(
                """DELETE FROM public.conversations WHERE id IN (
                       SELECT conversation_id FROM public.order_triage_claims WHERE id IN (%s, %s)
                   )""",
                (d07[1], d19[1]),
            )
