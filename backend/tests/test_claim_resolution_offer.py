"""Exercise the owner-scoped resolution offer against a disposable PostgreSQL ledger."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import os
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app import claim_photo_authenticity as authenticity, claim_photo_routing as routing
from app import claim_refund_reconciliation as refund_reconciliation
from app.config import settings
from app.main import app
from app.support_policy import SUPPORT_POLICY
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


def _confirm(claim, reference, *, key=None, headers=None, extra=None):
    return TestClient(app).post(
        f"/api/v1/claims/{claim[1]}/resolution-offer/confirm",
        headers={"Idempotency-Key": str(key or uuid4()), **(_auth(claim[0]) if headers is None else headers)},
        json={"confirmation_reference": reference, **(extra or {})},
    )


def _ref(offer, index=0):
    return offer["options"][index]["confirmation_reference"]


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
                ("SELECT * FROM public.claim_resolution_acceptances WHERE order_id = %s", (order,)),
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
    assert _ref(body) != _ref(body, 1)
    displayed = {**body, "options": [
        {key: value for key, value in option.items() if key != "confirmation_reference"} for option in body["options"]
    ]}
    assert displayed == {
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


@pytest.mark.parametrize("mutation", ["insert_event", "move_allocation"])
def test_confirmation_waits_for_ledger_writes_and_requotes_400_50_to_300_50(basket, test_postgres_dsn, mutation):
    dsn = test_postgres_dsn
    order, first, second, *_ = basket
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    with closing(psycopg2.connect(dsn)) as writer, writer.cursor() as cur, ThreadPoolExecutor(max_workers=1) as pool:
        cur.execute("UPDATE public.order_items SET quantity = 2 WHERE id = %s", (first,))
        cur.execute("UPDATE public.payment_records SET amount = 900.50 WHERE order_id = %s", (order,))
        if mutation == "move_allocation":
            event = _event(cur, order, "source_refund", 100, [(second, 100)])
        writer.commit()

        offer = _get(claim).json()
        assert offer["amount_inr"] == "400.50"
        if mutation == "insert_event":
            _event(cur, order, "source_refund", 100, [(first, 100)])
        else:
            cur.execute(
                "UPDATE public.payment_compensation_allocations SET order_item_id = %s WHERE compensation_reference = %s",
                (first, event),
            )
        # A read-only offer may see the committed snapshot while the writer is open.
        assert _get(claim).json() == offer
        key = uuid4()
        pending = pool.submit(_confirm, claim, _ref(offer), key=key)
        try:
            with closing(psycopg2.connect(dsn)) as observer:
                # A transaction caches pg_stat_activity and could miss the new API connection.
                observer.autocommit = True
                with observer.cursor() as check:
                    deadline = monotonic() + 5
                    while monotonic() < deadline and not pending.done():
                        check.execute(
                            """SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                               WHERE %s = ANY(pg_blocking_pids(pid)))""",
                            (writer.get_backend_pid(),),
                        )
                        if check.fetchone()[0]:
                            break
                        sleep(0.02)
                    else:
                        pytest.fail("Confirmation did not wait for the compensation writer")
        finally:
            writer.commit()

        stale = pending.result(timeout=5)
    assert stale.status_code == 409, stale.text
    assert stale.json()["status"] == "offer_changed"
    current = stale.json()["offer"]
    assert current == _get(claim).json()
    assert current["amount_inr"] == "300.50"
    assert _confirm(claim, _ref(offer), key=key).json() == stale.json()
    assert {_ref(current), _ref(current, 1)}.isdisjoint({_ref(offer), _ref(offer, 1)})
    assert _rows(dsn, "SELECT * FROM public.claim_resolution_acceptances WHERE order_id = %s", (order,)) == []
    assert _confirm(claim, _ref(current), key=key).json()["detail"]["code"] == "request_id_conflict"
    accepted = _confirm(claim, _ref(current))
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["option"]["amount_inr"] == "300.50"


@pytest.mark.parametrize(
    ("index", "choice"),
    [(0, "a refund to your original payment method"), (1, "store credit")],
)
def test_unchanged_choice_is_recorded_and_replayed_after_lost_response(basket, test_postgres_dsn, index, choice):
    dsn = test_postgres_dsn
    order, first, *_ = basket
    claim = _claim(dsn, basket)
    receipt = _verified(dsn, claim)
    offer = _get(claim).json()
    reference, key = _ref(offer, index), uuid4()

    # Discard the first response as a disconnected client would.
    _confirm(claim, reference, key=key)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        amount, allocations, acceptance, payment_reference, digest = _row(
            cur, """SELECT amount_inr, line_amounts, acceptance, payment_reference, terms_digest
                    FROM public.claim_resolution_acceptances WHERE claim_id = %s""",
            (claim[1],),
        )
        assert amount == Decimal("400.50") and allocations == {str(first): "400.50"}
        assert digest == reference.split(".")[1]
        assert _row(cur, "SELECT transaction_reference FROM public.payment_records WHERE order_id = %s",
                    (order,)) == (payment_reference,)
        assert _row(cur, "SELECT count(*) FROM public.payment_compensation_records WHERE order_id = %s", (order,)) == (0,)
        assert _row(cur, "SELECT status FROM public.payment_records WHERE order_id = %s", (order,)) == ("captured",)
        cur.execute("UPDATE public.payment_records SET status = 'pending' WHERE order_id = %s", (order,))

    replay = _confirm(claim, reference, key=key)
    assert replay.status_code == 200, replay.text
    assert replay.headers["cache-control"] == "private, no-store"
    assert replay.json() == _get(claim).json() == acceptance
    option = {name: value for name, value in offer["options"][index].items() if name != "confirmation_reference"}
    assert acceptance["option"] == option and acceptance["receipt_id"] == receipt
    assert acceptance["status"] == "choice_recorded" and acceptance["message"] == f"We recorded your choice of {choice}."
    conflict = _confirm(claim, _ref(offer, 1 - index), key=key)
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "request_id_conflict"


def test_confirm_superseded_receipt_requires_fresh_confirmation(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    original = _get(claim).json()
    newer = _upload(claim, _image_data(inverted=True))
    assert newer.status_code == 200, newer.text

    pending = _confirm(claim, _ref(original))
    assert pending.status_code == 409 and pending.json()["next_step"] == "await_photo_review"
    _run_checks(dsn)
    _route(dsn)
    changed = _confirm(claim, _ref(original))
    assert changed.status_code == 409 and changed.json()["status"] == "offer_changed"
    current = changed.json()["offer"]
    assert current["receipt_id"] == newer.json()["receipt_id"]
    assert current["amount_inr"] == original["amount_inr"]
    assert _confirm(claim, _ref(current)).status_code == 200


def test_confirm_verification_decision_no_longer_eligible(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, *_ = basket
    claim = _claim(dsn, basket)
    receipt = _verified(dsn, claim)
    offer = _get(claim).json()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.claim_photo_vision_checks
               SET findings = jsonb_set(findings, '{reported_issue,status}', '"inconclusive"')
               WHERE receipt_id = %s""",
            (receipt,),
        )
    _route(dsn)
    response = _confirm(claim, _ref(offer))
    assert response.status_code == 409
    assert response.json() == _get(claim).json()
    assert response.json()["status"] == "review_required" and response.json()["next_step"] == "specialist_review"
    assert _rows(dsn, "SELECT * FROM public.claim_resolution_acceptances WHERE order_id = %s", (order,)) == []


@pytest.mark.parametrize("change", ["refund_timing", "credit_validity", "policy_version", "payment_destination"])
def test_confirm_compares_current_terms_even_when_amount_is_unchanged(basket, test_postgres_dsn, monkeypatch, change):
    dsn = test_postgres_dsn
    order, *_ = basket
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    offer = _get(claim).json()
    index = 0
    if change == "refund_timing":
        monkeypatch.setitem(SUPPORT_POLICY["refund_business_days"], "Card", [6, 8])
    elif change == "credit_validity":
        monkeypatch.setitem(SUPPORT_POLICY, "credit_calendar_months", 6)
        index = 1
    elif change == "policy_version":
        monkeypatch.setitem(SUPPORT_POLICY, "version", "demo-retail-v2")
    else:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("UPDATE public.payment_records SET transaction_reference = %s WHERE order_id = %s",
                        (str(uuid4()), order))
    result = _confirm(claim, _ref(offer, index))
    assert result.status_code == 409 and result.json()["status"] == "offer_changed"
    current = result.json()["offer"]
    assert _ref(offer, index) != _ref(current, index)
    assert current["amount_inr"] == offer["amount_inr"] == "400.50"


def test_confirmation_denies_other_customers_and_altered_terms(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, *_, other_claim = basket
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    reference = _ref(_get(claim).json())
    assert _confirm(claim, reference, headers={}).status_code == 401
    assert _confirm(claim, reference, headers=_auth(claim[0], "agent")).status_code == 403
    assert _confirm(claim, reference, headers=_auth(other_claim[0])).status_code == 404
    assert _confirm(other_claim, reference).status_code == 400
    tampered = reference[:-1] + ("0" if reference[-1] != "0" else "1")
    denied = _confirm(claim, tampered)
    assert denied.status_code == 400 and denied.json()["detail"]["code"] == "invalid_confirmation_reference"
    assert _confirm(claim, reference, extra={"amount_inr": "999.00", "valid_calendar_months": 36}).status_code == 422
    assert _rows(dsn, "SELECT * FROM public.claim_resolution_acceptances WHERE order_id = %s", (order,)) == []


def test_concurrent_refund_and_credit_accept_only_one_choice(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, *_ = basket
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    offer = _get(claim).json()
    barrier = Barrier(2)

    def confirm(index):
        barrier.wait(timeout=5)
        return _confirm(claim, _ref(offer, index))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = sorted(pool.map(confirm, [0, 1]), key=lambda response: response.status_code)
    winner, conflict = responses
    assert winner.status_code == 200 and conflict.status_code == 409
    assert conflict.json() == {"status": "offer_already_accepted", "acceptance": winner.json()}
    assert _rows(dsn, "SELECT acceptance FROM public.claim_resolution_acceptances WHERE order_id = %s", (order,)) == [
        {"acceptance": winner.json()},
    ]


def test_confirmation_reserves_entitlement_against_other_claims_on_same_payment(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    first = _claim(dsn, basket, quantity=3)
    second = _claim(dsn, basket, quantity=3)
    _verified(dsn, first)
    assert _upload(second, _image_data(inverted=True)).status_code == 200
    _run_checks(dsn)
    _route(dsn)
    first_offer, second_offer = _get(first).json(), _get(second).json()
    assert first_offer["amount_inr"] == second_offer["amount_inr"] == "600.75"
    assert _confirm(first, _ref(first_offer)).status_code == 200
    competing = _confirm(second, _ref(second_offer))
    assert competing.status_code == 409 and competing.json()["status"] == "no_offer"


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
    assert rebuild_main(["--add-worker-recovery"]) == 0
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

        # This choice predates the queue columns and uses the original acceptance shape.
        acceptance_id = str(uuid4())
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO public.claim_resolution_acceptances
                       (claim_id, order_id, payment_reference, terms_digest, amount_inr, line_amounts, acceptance)
                   SELECT claim.id, claim.order_id, payment.transaction_reference, repeat('a', 64), 100.00,
                          jsonb_build_object(item.id::text, '100.00'),
                          jsonb_build_object(
                              'status', 'choice_recorded', 'claim_id', claim.id, 'acceptance_id', %s::uuid,
                              'receipt_id', receipt.id, 'policy_version', 'legacy', 'currency', 'INR',
                              'items', jsonb_build_array(jsonb_build_object(
                                  'line_id', item.id, 'name', 'Ear tips', 'quantity', 1, 'unit_price_inr', '100.00')),
                              'amount_inr', '100.00', 'accepted_at', now(),
                              'option', jsonb_build_object(
                                  'type', 'original_payment_method', 'amount_inr', '100.00',
                                  'payment_method', payment.payment_method, 'estimated_business_days', '[3,5]'::jsonb,
                                  'timing_from', 'approval'),
                              'message', 'We recorded your choice of a refund to your original payment method.')
                   FROM public.order_triage_claims claim
                   JOIN public.payment_records payment ON payment.order_id = claim.order_id
                   JOIN public.order_items item ON item.order_id = claim.order_id AND item.line_number = 1
                   JOIN public.claim_photo_receipts receipt ON receipt.claim_id = claim.id
                   WHERE claim.id = %s RETURNING acceptance, line_amounts""",
                (acceptance_id, d07[1]),
            )
            recorded, reserved_lines = cur.fetchone()

        assert rebuild_main(["--add-claim-refund-reconciliation"]) == 0
        assert rebuild_main(["--add-claim-refund-reconciliation"]) == 0
        assert rebuild_main(["--add-worker-recovery"]) == 0
        assert _get(d07).json()["message"] == recorded["message"]
        assert refund_reconciliation.run_batch(dsn) == 1
        assert refund_reconciliation.run_batch(dsn) == 0
        assert _get(d07).json()["message"] == "Your refund request is queued for specialist review."
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            assert _row(
                cur,
                """SELECT accepted.acceptance, accepted.line_amounts, ticket.customer_id, ticket.status
                   FROM public.claim_resolution_acceptances accepted
                   JOIN public.tickets ticket ON ticket.id = accepted.refund_reconciliation_ticket_id
                   WHERE accepted.claim_id = %s""",
                (d07[1],),
            ) == (recorded, reserved_lines, d07[0], "escalated")
            assert _row(cur, "SELECT count(*) FROM public.payment_compensation_records") == (0,)
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            if _row(cur, "SELECT to_regclass('public.claim_refund_reconciliation_pending_idx')")[0]:
                cur.execute(
                    """DELETE FROM public.tickets WHERE id IN (
                           SELECT refund_reconciliation_ticket_id FROM public.claim_resolution_acceptances
                           WHERE claim_id IN (%s, %s)
                       )""",
                    (d07[1], d19[1]),
                )
            cur.execute(
                """DELETE FROM public.conversations WHERE id IN (
                       SELECT conversation_id FROM public.order_triage_claims WHERE id IN (%s, %s)
                   )""",
                (d07[1], d19[1]),
            )
