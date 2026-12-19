"""Real PostgreSQL coverage for eligibility at cancellation confirmation."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json
import pytest

from app import tools
from app.agents.approval_service import execute_approved_action
from app.agents.order_agent import handle_order_request
from app.models import ApprovalStatus
from app.order_triage import _pre_shipment_guidance
from tests.conftest import _is_safe_test_database_dsn

pytestmark = pytest.mark.requires_postgres
ADDRESS = {"line1": "12 Test Lane", "city": "Pune", "state": "Maharashtra",
           "postal_code": "411001", "country": "IN"}


@pytest.fixture
def order_fixture(test_postgres_dsn):
    dsn = test_postgres_dsn
    if not _is_safe_test_database_dsn(dsn):
        pytest.skip("Order mutation tests require disposable loopback PostgreSQL.")
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute(
                """INSERT INTO public.customers (name, email)
                   VALUES ('Order policy test', %s) RETURNING id""",
                (f"{uuid4()}@example.test",),
            )
            owner, = cur.fetchone()

        def make_order(*, age=timedelta(minutes=20), processing=False, shipped=False):
            now = datetime.now(timezone.utc)
            purchased = now - age
            values = (owner, purchased, "shipped" if shipped else "active", Json(ADDRESS),
                      purchased + age / 4 if processing else None, purchased + age / 2 if shipped else None)
            with conn:
                cur.execute(
                    """INSERT INTO public.orders
                           (customer_id, product_id, order_date, status, shipping_address, processing_started_at, shipped_at)
                       VALUES (%s, 1, %s, %s, %s, %s, %s) RETURNING id""",
                    values,
                )
                order, = cur.fetchone()
            return order, now

        try:
            yield dsn, owner, make_order
        finally:
            with conn:
                cur.execute("DELETE FROM public.idempotency_records WHERE customer_id = %s", (owner,))
                cur.execute("DELETE FROM public.customers WHERE id = %s", (owner,))


def read_order(dsn, order):
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """SELECT customer_id, status, order_date, processing_started_at, shipped_at, shipping_address
               FROM public.orders WHERE id = %s""",
            (order,),
        )
        owner, status, purchased, processing, shipped, address = cur.fetchone()
    return {"customer_id": owner, "status": status, "order_date": purchased.isoformat(),
            "processing_started_at": processing, "shipped_at": shipped, "shipping_address": address}


def call_operation(dsn, owner, request, action, order, payload):
    with closing(psycopg2.connect(dsn, application_name=str(request))) as conn, conn, conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE service_role")
        cur.execute(
            "SELECT public.execute_idempotent_operation(%s, %s, %s, %s, %s, %s)",
            (owner, str(request), action, str(order), "test-policy", Json(payload)),
        )
        return cur.fetchone()[0]


@pytest.fixture
def database_adapter(order_fixture, monkeypatch):
    dsn, _, _ = order_fixture
    database = Mock()

    def table(name):
        assert name == "orders"
        selection = Mock()
        selection.select.return_value.eq.side_effect = lambda _, order: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[read_order(dsn, order)]),
        )
        return selection

    def rpc(name, params):
        assert name == "execute_idempotent_operation"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=call_operation(
            dsn, params["p_customer_id"], params["p_client_request_id"], params["p_operation_type"],
            params["p_canonical_target"], params["p_payload"],
        )))

    database.table.side_effect = table
    database.rpc.side_effect = rpc
    monkeypatch.setattr(tools, "supabase", database)
    return database


async def offer(owner, order):
    session = str(uuid4())
    result = await handle_order_request({"message": f"Cancel order #{order}", "intent": "order_cancellation",
                                         "customer_id": owner, "session_id": session})
    return session, result["pending_approval"]


@pytest.mark.parametrize("processing", [False, True])
async def test_confirm_eligible_order_and_replay_same_result(order_fixture, database_adapter, processing):
    dsn, owner, make_order = order_fixture
    order, _ = make_order(age=timedelta(minutes=65), processing=processing)
    before = read_order(dsn, order)
    session, approval = await offer(owner, order)
    assert read_order(dsn, order) == before
    first = await execute_approved_action(approval, owner, session, cancellation={"reason": "mistake"})
    second = await execute_approved_action(approval, owner, session, cancellation={"reason": "mistake"})
    assert first.status is second.status is ApprovalStatus.SUCCEEDED
    assert first.raw_result == second.raw_result
    assert read_order(dsn, order) == {**before, "status": "cancelled"}
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM public.idempotency_records WHERE customer_id = %s", (owner,))
        assert cur.fetchone() == (1,)
        cur.execute("SELECT reason, explanation, request_id::text FROM public.order_cancellation_reasons WHERE order_id=%s", (order,))
        assert cur.fetchone() == ("mistake", None, str(approval["operation_key"]))


@pytest.mark.parametrize("details", [{}, {"reason": "other", "explanation": "  "}, {"reason": "unknown"}])
async def test_invalid_reason_leaves_active_order_intact(order_fixture, details):
    dsn, owner, make_order = order_fixture
    order, _ = make_order()
    before = read_order(dsn, order)
    result = call_operation(dsn, owner, uuid4(), "cancel_order", order, {"status": "cancelled", **details})
    assert "reason" in result["error"]
    assert read_order(dsn, order) == before


async def test_shipped_and_cross_customer_confirmations_leave_order_intact(order_fixture, database_adapter):
    dsn, owner, make_order = order_fixture
    shipped, _ = make_order(shipped=True)
    before = read_order(dsn, shipped)
    session, approval = await offer(owner, shipped)
    denied = await execute_approved_action(approval, owner, session, cancellation={"reason": "mistake"})
    assert denied.status is ApprovalStatus.FAILED
    assert "before shipment" in denied.response_text and "Check the order status in Order help" in denied.response_text
    assert read_order(dsn, shipped) == before

    order, _ = make_order()
    before = read_order(dsn, order)
    session, approval = await offer(2, order)
    denied = await execute_approved_action(approval, 2, session)
    assert denied.status is ApprovalStatus.FAILED
    assert "Check your order number in Order help" in denied.response_text
    # Exercise the final RPC as well as the chat adapter's early ownership check.
    request = str(uuid4())
    try:
        direct = call_operation(dsn, 2, request, "cancel_order", order, {"status": "cancelled", "reason": "mistake"})
        assert "not found or does not belong to you" in direct["error"]
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.idempotency_records WHERE customer_id = 2 AND client_request_id = %s", (request,))
    assert read_order(dsn, order) == before


def test_cancellation_rpc_denies_legacy_order_without_owner(order_fixture):
    dsn, owner, make_order = order_fixture
    order, _ = make_order()
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("UPDATE public.orders SET customer_id = NULL WHERE id = %s", (order,))
        try:
            before = read_order(dsn, order)
            result = call_operation(dsn, owner, uuid4(), "cancel_order", order, {"status": "cancelled", "reason": "mistake"})
            assert "not found or does not belong to you" in result["error"]
            assert read_order(dsn, order) == before
        finally:
            with conn:
                cur.execute("UPDATE public.orders SET customer_id = %s WHERE id = %s", (owner, order))


async def test_concurrent_shipment_wins_between_offer_and_confirmation(order_fixture, database_adapter):
    dsn, owner, make_order = order_fixture
    order, _ = make_order()
    before = read_order(dsn, order)
    session, approval = await offer(owner, order)
    with closing(psycopg2.connect(dsn)) as fulfillment, closing(psycopg2.connect(dsn)) as observer:
        observer.autocommit = True
        with fulfillment, fulfillment.cursor() as writer, observer.cursor() as watcher:
            writer.execute("UPDATE public.orders SET status = 'shipped', shipped_at = clock_timestamp() "
                           "WHERE id = %s RETURNING shipped_at", (order,))
            shipped, = writer.fetchone()
            confirmation = asyncio.create_task(execute_approved_action(approval, owner, session, cancellation={"reason": "mistake"}))
            deadline = monotonic() + 5
            while monotonic() < deadline:
                watcher.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE application_name = %s "
                    "AND %s = ANY(pg_blocking_pids(pid)))",
                    (approval["operation_key"], fulfillment.get_backend_pid()),
                )
                if watcher.fetchone()[0]:
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("Confirmation did not wait for the fulfillment row lock.")
        # The shipment commits at the end of the transaction above.
        result = await confirmation
    assert result.status is ApprovalStatus.FAILED
    assert "before shipment" in result.response_text and "Check the order status in Order help" in result.response_text
    assert read_order(dsn, order) == {**before, "status": "shipped", "shipped_at": shipped}
    retry = await execute_approved_action(approval, owner, session, cancellation={"reason": "mistake"})
    assert retry.raw_result == result.raw_result
    assert read_order(dsn, order)["status"] == "shipped"


@pytest.mark.parametrize(("age", "processing", "shipped", "guidance"), [
    (timedelta(minutes=59, seconds=59), False, False, "Contact support promptly"),
    (timedelta(minutes=60), False, False, "window has closed"),
    (timedelta(minutes=20), True, False, "Processing has already started"),
    (timedelta(minutes=20), False, True, "before processing or shipment"),
])
def test_shipping_address_guidance_and_no_supported_write(order_fixture, age, processing, shipped, guidance):
    dsn, owner, make_order = order_fixture
    order, now = make_order(age=age, processing=processing, shipped=shipped)
    before = read_order(dsn, order)
    message = _pre_shipment_guidance(before, now)
    assert guidance in message
    assert "contact support" in message.lower()
    assert "ask in chat to change" not in message
    result = call_operation(dsn, owner, uuid4(), "change_shipping_address", order,
                            {"shipping_address": {**ADDRESS, "line1": "99 Other Lane"}})
    assert result["error"] == "Unknown operation type: change_shipping_address"
    assert read_order(dsn, order) == before
