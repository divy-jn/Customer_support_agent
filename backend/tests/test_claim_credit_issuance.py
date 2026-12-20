"""Integration coverage for accepted store-credit issuance."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from threading import Barrier

import psycopg2
import pytest
from fastapi.testclient import TestClient

from app.claim_credit_issuance import _issue, run_batch
from app.claim_resolution_offer import _quote
from app.claim_photos import _claim_facts
from app.main import app
from app.support_policy import SUPPORT_POLICY
from app import claim_photo_authenticity as authenticity, claim_photo_routing as routing
from tests.test_claim_photos import _auth, claims
from tests.test_claim_photo_worker import _start_worker, _wait_for, fake_vision_service
from tests.test_claim_resolution_offer import (
    _claim, _confirm, _event, _get, _ref, _upload, _verified, basket,
)
from tests.test_claim_photos import _row
from tests.test_claim_photo_report import _run_checks
from tests.test_claim_photo_verification import _image_data

pytestmark = pytest.mark.requires_postgres


def _status(claim, *, headers=None):
    return TestClient(app).get(
        f"/api/v1/claims/{claim[1]}/resolution-credit",
        headers=_auth(claim[0]) if headers is None else headers,
    )


def _credit_exists(dsn, claim):
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        return _row(
            cur, "SELECT EXISTS (SELECT 1 FROM public.customer_credits WHERE claim_id = %s)", (claim[1],),
        )[0]


def _accepted_300_50(dsn, basket, *, option=1):
    order, first, *_ = basket
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.order_items SET quantity = 2 WHERE id = %s", (first,))
        cur.execute("UPDATE public.payment_records SET amount = 900.50 WHERE order_id = %s", (order,))
        _event(cur, order, "source_refund", 100, [(first, 100)])
    claim = _claim(dsn, basket)
    _verified(dsn, claim)
    offer = _get(claim).json()
    assert offer["amount_inr"] == "300.50"
    accepted = _confirm(claim, _ref(offer, option))
    assert accepted.status_code == 200, accepted.text
    return claim, accepted.json()


def test_issued_300_50_transfers_reservation_and_owner_can_read(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    order, first, _, _, _, other = basket
    claim, accepted = _accepted_300_50(dsn, basket)
    before = _status(claim)
    assert before.status_code == 200 and before.json()["status"] == "credit_choice_recorded"
    assert before.json()["acceptance"] == accepted
    assert _status(claim, headers=_auth(other[0])).status_code == 404
    assert _status(claim, headers={}).status_code == 401

    assert run_batch(dsn) == (1, 0)
    issued = _status(claim)
    assert issued.status_code == 200 and issued.headers["cache-control"] == "private, no-store"
    body = issued.json()
    assert body["status"] == "credit_issued"
    assert body["amount_inr"] == "300.50" and body["currency"] == "INR"
    assert body["acceptance_id"] == accepted["acceptance_id"]
    assert body["credit_reference"] == f"store-credit:{accepted['acceptance_id']}"
    assert body["message"] == "Your store credit has been issued."
    assert _status(claim, headers=_auth(other[0])).status_code == 404
    assert _get(claim).json() == accepted

    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        assert _row(cur, "SELECT count(*) FROM public.customer_credits WHERE claim_id = %s", (claim[1],)) == (1,)
        assert _row(
            cur, "SELECT kind, state, amount_inr FROM public.payment_compensation_records WHERE compensation_reference = %s",
            (body["credit_reference"],),
        ) == ("store_credit", "settled", Decimal("300.50"))
        assert _row(
            cur, "SELECT order_item_id, amount_inr FROM public.payment_compensation_allocations WHERE compensation_reference = %s",
            (body["credit_reference"],),
        ) == (first, Decimal("300.50"))
        assert _row(
            cur, "SELECT issued_credit_reference FROM public.claim_resolution_acceptances WHERE claim_id = %s",
            (claim[1],),
        ) == (body["credit_reference"],)
        assert _row(
            cur, """SELECT COALESCE(sum(amount_inr), 0) FROM public.payment_compensation_records
                    WHERE order_id = %s AND kind = 'store_credit'""",
            (order,),
        ) == (Decimal("300.50"),)
    second = _claim(dsn, basket)
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        facts = _claim_facts(cur, second[0], second[1])
        assert _quote(cur, second[1], second[0], facts["lines"]).line_amounts == {}
    assert run_batch(dsn) == (0, 0)


def test_normal_worker_issues_committed_credit(basket, test_postgres_dsn, fake_vision_service, tmp_path):
    dsn = test_postgres_dsn
    claim, _ = _accepted_300_50(dsn, basket)
    with _start_worker(dsn, fake_vision_service, tmp_path, "credit-issuance") as worker:
        _wait_for(lambda: _status(claim).json()["status"], "credit_issued", worker, timeout=75)
    assert _status(claim).json()["amount_inr"] == "300.50"


def test_competing_workers_and_restart_replay_one_issuance(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, accepted = _accepted_300_50(dsn, basket)
    gate = Barrier(2)
    def process():
        gate.wait(timeout=5)
        return run_batch(dsn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: process(), range(2)))
    assert sorted(outcomes) == [(0, 0), (1, 0)]
    issued = _status(claim).json()
    assert issued["acceptance_id"] == accepted["acceptance_id"]
    assert run_batch(dsn) == (0, 0)
    assert _status(claim).json() == issued
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        assert _row(
            cur, "SELECT count(*) FROM public.payment_compensation_records WHERE compensation_reference = %s",
            (issued["credit_reference"],),
        ) == (1,)


def test_rollback_preserves_reservation_and_retry_issues(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, _ = _accepted_300_50(dsn, basket)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """CREATE FUNCTION public.reject_test_credit() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN RAISE EXCEPTION 'test issuance rollback'; END $$"""
        )
        cur.execute(
            """CREATE TRIGGER reject_test_credit BEFORE INSERT ON public.customer_credits
               FOR EACH ROW EXECUTE FUNCTION public.reject_test_credit()"""
        )
    try:
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            started, = _row(cur, "SELECT clock_timestamp()", ())
            assert run_batch(dsn, retry_delay=0.4) == (0, 1)
            attempts, due = _row(cur, """SELECT credit_issue_attempts, credit_next_attempt_at
                                         FROM public.claim_resolution_acceptances WHERE claim_id = %s""", (claim[1],))
            assert attempts == 1 and (due - started).total_seconds() >= 0.4
            assert _row(cur, "SELECT issued_credit_reference FROM public.claim_resolution_acceptances WHERE claim_id = %s",
                        (claim[1],)) == (None,)
            assert _row(cur, "SELECT count(*) FROM public.customer_credits WHERE claim_id = %s", (claim[1],)) == (0,)
            assert _row(cur, "SELECT count(*) FROM public.payment_compensation_records WHERE kind = 'store_credit'") == (0,)
            assert _status(claim).json()["status"] == "credit_choice_recorded"
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DROP TRIGGER reject_test_credit ON public.customer_credits")
            cur.execute("DROP FUNCTION public.reject_test_credit()")
            cur.execute(
                """UPDATE public.claim_resolution_acceptances
                   SET credit_next_attempt_at = clock_timestamp() WHERE claim_id = %s""",
                (claim[1],),
            )
    assert run_batch(dsn) == (1, 0)


@pytest.mark.parametrize("db_zone", ["UTC", "Asia/Kolkata"])
def test_month_end_expiry_uses_calendar_months(basket, test_postgres_dsn, monkeypatch, db_zone):
    monkeypatch.setenv("PGOPTIONS", f"-c timezone={db_zone}")
    dsn = test_postgres_dsn
    claim, _ = _accepted_300_50(dsn, basket)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        assert _issue(cur, claim[1], issued_at=datetime(2024, 2, 29, 12, 30, tzinfo=timezone.utc))
    issued = _status(claim).json()
    assert issued["issued_at"] == "2024-02-29T12:30:00Z"
    assert issued["expires_at"] == "2025-02-28T12:30:00Z"


def test_refund_acceptance_stays_recorded_for_later_execution(basket, test_postgres_dsn):
    dsn = test_postgres_dsn
    claim, accepted = _accepted_300_50(dsn, basket, option=0)
    assert run_batch(dsn) == (0, 0)
    result = _status(claim)
    assert result.status_code == 200
    assert result.json() == {"status": "refund_choice_recorded", "acceptance": accepted}
    assert _get(claim).json() == accepted
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        assert _row(cur, "SELECT count(*) FROM public.customer_credits WHERE claim_id = %s", (claim[1],)) == (0,)


def test_failed_first_credit_does_not_starve_second_after_worker_restart(
    basket, test_postgres_dsn, fake_vision_service, tmp_path, monkeypatch,
):
    dsn = test_postgres_dsn
    first, first_acceptance = _accepted_300_50(dsn, basket)
    _, _, _, product, d07, d19 = basket
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        second_order, second_item = _row(
            cur,
            """SELECT claim.order_id, item.id FROM public.order_triage_claims claim
               JOIN public.order_items item ON item.order_id = claim.order_id
               WHERE claim.id = %s""",
            (d19[1],),
        )
        cur.execute(
            """UPDATE public.payment_records SET status = 'captured',
                      compensation_history_complete = true WHERE order_id = %s""",
            (second_order,),
        )
        cur.execute(
            """UPDATE public.claim_resolution_acceptances
               SET credit_next_attempt_at = '2000-01-01'::timestamptz WHERE claim_id = %s""",
            (first[1],),
        )
    second_basket = (second_order, second_item, second_item, product, d19, d07)
    second = _claim(dsn, second_basket, quantity=1)
    assert _upload(second, _image_data(inverted=True)).status_code == 200
    _run_checks(dsn)
    routing.run_batch(dsn, authenticity.configured_detector_identity(), batch_size=16)
    second_offer = _get(second).json()
    assert second_offer["amount_inr"] == "200.00"

    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """CREATE FUNCTION public.reject_first_credit() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN
                   IF NEW.claim_id = '%s'::uuid THEN
                       RAISE EXCEPTION 'first credit temporarily unavailable';
                   END IF;
                   RETURN NEW;
               END $$""" % first[1]
        )
        cur.execute(
            """CREATE TRIGGER reject_first_credit BEFORE INSERT ON public.customer_credits
               FOR EACH ROW EXECUTE FUNCTION public.reject_first_credit()"""
        )
    monkeypatch.setenv("CLAIM_PHOTO_WORKER_BATCH_SIZE", "1")
    def first_attempt_recorded():
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            return _row(
                cur, "SELECT credit_issue_attempts FROM public.claim_resolution_acceptances WHERE claim_id = %s",
                (first[1],),
            )[0] >= 1

    try:
        with _start_worker(dsn, fake_vision_service, tmp_path, "first-attempt", retry_seconds=300) as worker:
            _wait_for(first_attempt_recorded, True, worker, timeout=75)
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            attempts, due, reservation = _row(
                cur, """SELECT credit_issue_attempts, credit_next_attempt_at, issued_credit_reference
                        FROM public.claim_resolution_acceptances WHERE claim_id = %s""",
                (first[1],),
            )
            assert attempts == 1 and due > datetime.now(timezone.utc) and reservation is None
        # Confirm only after the first worker has exited, so it could not issue this credit.
        assert _confirm(second, _ref(second_offer, 1)).status_code == 200
        assert _status(second).json()["status"] == "credit_choice_recorded"
        assert not _credit_exists(dsn, second)
        with _start_worker(dsn, fake_vision_service, tmp_path, "after-restart", retry_seconds=10) as worker:
            _wait_for(lambda: _credit_exists(dsn, second), True, worker, timeout=75)
            assert _status(first).json()["status"] == "credit_choice_recorded"
            with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
                assert _row(cur, "SELECT credit_issue_attempts FROM public.claim_resolution_acceptances WHERE claim_id = %s",
                            (first[1],)) == (1,)
            with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
                cur.execute("DROP TRIGGER reject_first_credit ON public.customer_credits")
                cur.execute("DROP FUNCTION public.reject_first_credit()")
                # Drive the retry clock explicitly. Cold worker startup can exceed ten seconds.
                cur.execute("""UPDATE public.claim_resolution_acceptances
                               SET credit_next_attempt_at = clock_timestamp() WHERE claim_id = %s""", (first[1],))
            _wait_for(lambda: _credit_exists(dsn, first), True, worker)
        assert _status(first).json()["credit_reference"] == f"store-credit:{first_acceptance['acceptance_id']}"
        assert run_batch(dsn, batch_size=1) == (0, 0)
        with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
            assert _row(cur, "SELECT count(*) FROM public.customer_credits WHERE claim_id = %s",
                        (first[1],)) == (1,)
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DROP TRIGGER IF EXISTS reject_first_credit ON public.customer_credits")
            cur.execute("DROP FUNCTION IF EXISTS public.reject_first_credit()")


def test_accepted_six_month_credit_survives_policy_change(basket, test_postgres_dsn, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setitem(SUPPORT_POLICY, "credit_calendar_months", 6)
    claim, accepted = _accepted_300_50(dsn, basket)
    assert accepted["option"]["valid_calendar_months"] == 6
    monkeypatch.setitem(SUPPORT_POLICY, "credit_calendar_months", 12)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        assert _issue(cur, claim[1], issued_at=datetime(2024, 8, 31, 12, 30, tzinfo=timezone.utc))
    issued = _status(claim).json()
    assert issued["issued_at"] == "2024-08-31T12:30:00Z"
    assert issued["expires_at"] == "2025-02-28T12:30:00Z"
    assert _get(claim).json() == accepted
