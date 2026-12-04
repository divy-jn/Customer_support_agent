from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import psycopg2
import pytest
from psycopg2.extras import Json

from app import tools
from app.order_triage import handle_triage_action
from tests.conftest import _is_safe_test_database_dsn, get_test_postgres_dsn
from tests.test_order_triage import request_action

pytestmark = pytest.mark.requires_postgres


@pytest.fixture(scope="module")
def triage_data():
    dsn = get_test_postgres_dsn()
    if not _is_safe_test_database_dsn(dsn) or psycopg2.extensions.parse_dsn(dsn)["dbname"] == "intellisupport_demo":
        pytest.skip("Order triage requires a disposable loopback test database.")

    suffix = uuid4().hex
    with closing(psycopg2.connect(dsn)) as conn:
        with conn, conn.cursor() as cur:
            def insert(query, *params):
                cur.execute(query + " RETURNING id", params)
                return cur.fetchone()[0]

            mira, asha = [
                insert("INSERT INTO customers (name, email) VALUES (%s, %s)", name, f"{suffix}-{name}@example.test")
                for name in ("Mira", "Asha")
            ]
            buds, hub = [
                insert(
                    "INSERT INTO products (sku, name, category, price, warranty_months, in_box_accessories) "
                    "VALUES (%s, %s, 'accessories', 100, 6, %s)",
                    f"{suffix}-{name}", name, accessories,
                )
                for name, accessories in (("BassBuds TWS", ["Charging case", "Ear tips"]), ("USB-C Ethernet Hub", []))
            ]
            d07, multi = [
                insert(
                    "INSERT INTO orders (customer_id, product_id, status, order_date, shipped_at, delivered_at) "
                    "VALUES (%s, %s, 'delivered', NOW() - interval '3 days', NOW() - interval '2 days', "
                    "NOW() - interval '1 day')",
                    mira, product,
                )
                for product in (buds, hub)
            ]
            d07_buds, d07_hub, multi_hub, multi_buds = [
                insert(
                    "INSERT INTO order_items (order_id, line_number, product_id, quantity, unit_price_inr) "
                    "VALUES (%s, %s, %s, %s, 100)",
                    order, line, product, quantity,
                )
                for order, line, product, quantity in (
                    (d07, 1, buds, 1), (d07, 2, hub, 1), (multi, 1, hub, 3), (multi, 2, buds, 1),
                )
            ]

        try:
            yield {
                "dsn": dsn, "mira": mira, "asha": asha, "d07": d07, "multi": multi,
                "d07_buds": d07_buds, "d07_hub": d07_hub, "multi_hub": multi_hub, "multi_buds": multi_buds,
            }
        finally:
            with conn, conn.cursor() as cur:
                cur.execute("DELETE FROM customers WHERE id IN (%s, %s)", (mira, asha))
                cur.execute("DELETE FROM products WHERE id IN (%s, %s)", (buds, hub))


@pytest.fixture
def chat(triage_data):
    customer = triage_data["mira"]
    session = str(uuid4())

    def submit(kind=None, revision=0, *, customer_id=customer, request_id=None, **fields):
        request = request_action(kind, revision, request_id, **fields) if kind else None
        return call_rpc(triage_data["dsn"], customer_id, session, request)

    return submit, session


def call_rpc(dsn, customer_id, session, request):
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE service_role")
        cur.execute("SELECT public.order_triage(%s, %s, %s, %s, %s)", (
            customer_id, session,
            request["client_request_id"] if request else None,
            request["revision"] if request else None,
            Json(request["action"]) if request else None,
        ))
        return cur.fetchone()[0]


def test_d07_accessory_uses_only_selected_line_and_restores(triage_data, chat):
    submit, _ = chat
    order = triage_data["d07"]
    buds = triage_data["d07_buds"]
    listed = next(row for row in submit("open")["orders"] if row["id"] == order)
    assert listed["items"] == ["BassBuds TWS", "USB-C Ethernet Hub"]
    chosen = submit("select_order", order_id=order, order_status=listed["status"])
    assert chosen["state"]["order"] == {"id": order, "status": "delivered"}
    lines = submit("select_issue", 1, issue="missing_contents")["state"]["lines"]
    assert [line["id"] for line in lines] == [buds, triage_data["d07_hub"]]
    assert lines[0]["accessories"] == ["Charging case", "Ear tips"]
    assert lines[1]["accessories"] == []
    partial = submit("select_lines", 2, lines=[{"line_id": buds, "quantity": 1}])["state"]
    assert partial["step"] == "accessories"
    assert submit()["state"] == partial
    assert submit("select_accessories", 3, lines=[{"line_id": buds, "accessory": "Power adapter"}])["status"] == "invalid"
    summary = submit("select_accessories", 3, lines=[{"line_id": buds, "accessory": "Ear tips"}])["state"]
    assert summary["step"] == "review"
    assert summary["selected_lines"] == [
        {"line_id": buds, "name": "BassBuds TWS", "quantity": 1, "accessory": "Ear tips"},
    ]
    assert summary["claim_id"] == chosen["state"]["claim_id"]
    assert submit()["state"] == summary


def test_multiple_lines_allow_partial_quantities_and_keep_distinct_reports(triage_data, chat):
    submit, _ = chat
    hub, buds = triage_data["multi_hub"], triage_data["multi_buds"]
    submit("select_order", order_id=triage_data["multi"], order_status="delivered")
    submit("select_issue", 1, issue="missing_contents")
    for quantity in (0, -1, 1.5, 4):
        assert submit("select_lines", 2, lines=[{"line_id": hub, "quantity": quantity}])["status"] == "invalid"
    assert submit("select_lines", 2, lines=[{"line_id": triage_data["d07_hub"], "quantity": 1}])["status"] == "invalid"
    assert submit("select_lines", 2, lines=[{"line_id": hub, "quantity": 1}] * 2)["status"] == "invalid"
    response = submit("select_lines", 2, lines=[{"line_id": hub, "quantity": 2}, {"line_id": buds, "quantity": 1}])
    assert response["state"]["step"] == "accessories"
    choices = [{"line_id": hub, "accessory": None}, {"line_id": buds, "accessory": "Ear tips"}]
    assert submit("select_accessories", 3, lines=[choices[0]] * 2)["status"] == "invalid"
    assert submit("select_accessories", 3, lines=[dict(choices[0], accessory="Ear tips"), choices[1]])["status"] == "invalid"
    result = submit("select_accessories", 3, lines=choices)
    assert result["state"]["step"] == "review"
    assert [(line["quantity"], line["accessory"]) for line in result["state"]["selected_lines"]] == [
        (2, None), (1, "Ear tips"),
    ]


@pytest.mark.parametrize("change", ["lower_quantity", "remove_line"])
def test_accessory_submission_revalidates_saved_basket(triage_data, chat, change):
    submit, _ = chat
    order, buds = triage_data["multi"], triage_data["multi_buds"]
    with closing(psycopg2.connect(triage_data["dsn"])) as conn:
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO order_items (order_id, line_number, product_id, quantity, unit_price_inr) "
                "SELECT order_id, 3, product_id, 3, unit_price_inr FROM order_items WHERE id = %s RETURNING id",
                (triage_data["multi_hub"],),
            )
            (changed_line,) = cur.fetchone()

        try:
            claim = submit("select_order", order_id=order, order_status="delivered")["state"]
            submit("select_issue", 1, issue="missing_contents")
            lines = [{"line_id": buds, "quantity": 1}, {"line_id": changed_line, "quantity": 3}]
            assert submit("select_lines", 2, lines=lines)["state"]["step"] == "accessories"
            with conn, conn.cursor() as cur:
                if change == "lower_quantity":
                    cur.execute("UPDATE order_items SET quantity = 2 WHERE id = %s", (changed_line,))
                else:
                    cur.execute("DELETE FROM order_items WHERE id = %s", (changed_line,))

            choices = [{"line_id": buds, "accessory": "Ear tips"}, {"line_id": changed_line, "accessory": None}]
            result = submit("select_accessories", 3, lines=choices)
            assert result["status"] == "basket_changed" and result["outcome"] is None
            assert "Select the affected items and quantities again" in result["message"]
            state = result["state"]
            assert (state["claim_id"], state["step"], state["revision"]) == (claim["claim_id"], "lines", 4)
            assert state["issue"] == "missing_contents" and state["selected_lines"] == []
            current = {line["id"]: line["quantity"] for line in state["lines"]}
            assert current[buds] == 1
            assert current.get(changed_line) == (2 if change == "lower_quantity" else None)
            retry = submit("select_accessories", 3, lines=choices)
            assert retry["status"] == "stale" and retry["state"] == state
            assert submit()["state"] == state

            assert submit("select_lines", 4, lines=lines[:1])["state"]["step"] == "accessories"
            summary = submit("select_accessories", 5, lines=choices[:1])["state"]
            assert summary["step"] == "review"
            assert [line["line_id"] for line in summary["selected_lines"]] == [buds]
        finally:
            with conn, conn.cursor() as cur:
                cur.execute("DELETE FROM order_items WHERE id = %s", (changed_line,))


def test_pre_shipment_help_reads_recorded_fulfillment_without_advancing_claim(triage_data, chat):
    submit, _ = chat
    with closing(psycopg2.connect(triage_data["dsn"])) as conn, conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO orders (customer_id, product_id, status, order_date, processing_started_at) "
            "SELECT customer_id, product_id, 'active', '2026-12-02 07:35Z', '2026-12-02 07:55Z' "
            "FROM orders WHERE id = %s RETURNING id",
            (triage_data["d07"],),
        )
        (order,) = cur.fetchone()
    state = submit("select_order", order_id=order, order_status="active")["state"]
    result = submit("select_issue", 1, issue="pre_shipment_help")
    assert result["status"] == "ok" and result["state"] == state and result["outcome"] is None
    facts = result["pre_shipment"]
    assert facts["status"] == "active" and facts["shipped_at"] is None
    assert datetime.fromisoformat(facts["order_date"]) == datetime(2026, 12, 2, 7, 35, tzinfo=timezone.utc)
    assert datetime.fromisoformat(facts["processing_started_at"]) == datetime(2026, 12, 2, 7, 55, tzinfo=timezone.utc)

    with closing(psycopg2.connect(triage_data["dsn"])) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE orders SET status = 'shipped', shipped_at = '2026-12-02 07:59Z' WHERE id = %s", (order,))
    shipped = submit("select_issue", 1, issue="pre_shipment_help")
    assert shipped["status"] == "order_changed" and "pre_shipment" not in shipped
    assert [issue["id"] for issue in shipped["state"]["issues"]] == ["tracking", "delivery_delay"]


@pytest.fixture
def assess_from_read_only_connection(triage_data, monkeypatch):
    dsn = triage_data["dsn"]

    def load_facts(customer_id, claim_id):
        with closing(psycopg2.connect(dsn)) as conn:
            conn.set_session(readonly=True)
            with conn, conn.cursor() as cur:
                cur.execute("SET LOCAL ROLE service_role")
                cur.execute("SELECT public.load_claim_assessment(%s, %s)", (customer_id, claim_id))
                return cur.fetchone()[0]

    def rpc(name, params):
        assert name == "load_claim_assessment"

        def execute():
            return SimpleNamespace(data=load_facts(params["p_customer_id"], params["p_claim_id"]))

        return SimpleNamespace(execute=execute)

    monkeypatch.setattr(tools, "supabase", SimpleNamespace(rpc=rpc))
    return load_facts


def test_completed_accessory_claim_reads_purchase_facts_and_can_be_reassessed(
    triage_data, chat, assess_from_read_only_connection,
):
    submit, session = chat
    order, buds = triage_data["d07"], triage_data["d07_buds"]
    mira, asha = triage_data["mira"], triage_data["asha"]
    draft = submit("select_order", order_id=order, order_status="delivered")["state"]
    request = request_action("assess_claim", 1, claim_id=draft["claim_id"])
    unavailable = handle_triage_action(mira, session, request)
    assert unavailable["status"] == "not_found"
    assert assess_from_read_only_connection(mira, draft["claim_id"]) is None
    submit("select_issue", 1, issue="missing_contents")
    submit("select_lines", 2, lines=[{"line_id": buds, "quantity": 1}])
    done = submit("select_accessories", 3, lines=[{"line_id": buds, "accessory": "Ear tips"}])["state"]
    assert done["step"] == "review"
    request["revision"] = done["revision"]

    assert handle_triage_action(asha, session, request) == unavailable
    missing_payment = handle_triage_action(mira, session, request)["assessment"]
    assert missing_payment["next_step"] == "specialist_review"
    assert "verify the payment" in missing_payment["message"]

    with closing(psycopg2.connect(triage_data["dsn"])) as conn, conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO payment_records (order_id, customer_id, transaction_reference, status, amount, payment_method) "
            "VALUES (%s, %s, %s, 'captured', 200, 'UPI')", (order, mira, str(uuid4())),
        )
        cur.execute("UPDATE products SET price = 999 WHERE id = (SELECT product_id FROM order_items WHERE id = %s)", (buds,))

    facts = assess_from_read_only_connection(mira, done["claim_id"])
    assert facts["completed_at"] and facts["delivered_at"]
    assert facts["basket_total"] == "200.00"
    assert facts["lines"] == [{
        "line_id": buds, "quantity": 1, "purchased_quantity": 1, "unit_price_inr": "100.00",
        "category": "accessories", "warranty_months": 6, "accessory": "Ear tips", "accessory_included": True,
    }]
    result = handle_triage_action(mira, session, request)
    assert result == handle_triage_action(mira, session, request_action(
        "assess_claim", done["revision"], claim_id=done["claim_id"],
    ))
    assessment = result["assessment"]
    assert set(assessment) == {"claim_id", "next_step", "message", "policy_version"}
    assert assessment["claim_id"] == done["claim_id"]
    assert assessment["next_step"] == "evidence_required"
    assert assessment["policy_version"] == "demo-retail-v1"
    assert submit()["state"] == done


def test_legacy_claim_assessment_is_stable_across_photo_deadline(
    triage_data, chat, assess_from_read_only_connection, monkeypatch,
):
    from app import claim_assessment

    submit, session = chat
    order = triage_data["multi"]
    owner = triage_data["mira"]
    submit("select_order", order_id=order, order_status="delivered")
    submit("select_issue", 1, issue="wrong_item")
    line_id = triage_data["multi_buds"]
    state = submit("select_lines", 2, lines=[{"line_id": line_id, "quantity": 1}])["state"]
    assert state["step"] == "review"
    with closing(psycopg2.connect(triage_data["dsn"])) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE order_triage_claims SET completed_at=NULL WHERE id=%s", (state["claim_id"],))
        cur.execute(
            "INSERT INTO payment_records (order_id, customer_id, transaction_reference, status, amount, payment_method) "
            "SELECT %s,%s,%s,'captured',sum(quantity*unit_price_inr),'UPI' FROM order_items WHERE order_id=%s",
            (order, owner, str(uuid4()), order),
        )
    facts = assess_from_read_only_connection(owner, state["claim_id"])
    assert facts["completed_at"] is None
    deadline = datetime.fromisoformat(facts["delivered_at"]) + timedelta(hours=48)

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz):
            return clock.astimezone(tz)

    monkeypatch.setattr(claim_assessment, "datetime", FixedClock)
    for clock in (deadline - datetime.resolution, deadline, deadline + datetime.resolution):
        request = request_action("assess_claim", state["revision"], claim_id=state["claim_id"])
        assert handle_triage_action(owner, session, request) == {
            "status": "ok",
            "message": None,
            "assessment": {
                "claim_id": state["claim_id"],
                "policy_version": "demo-retail-v1",
                "next_step": "specialist_review",
                "message": "A specialist needs to verify when this issue was reported.",
            },
        }, f"Assessment at {clock.isoformat()}"

    assert submit()["state"] == state
    assert assess_from_read_only_connection(owner, state["claim_id"]) == facts


def test_other_customer_cannot_list_select_restore_or_mutate(triage_data, chat):
    submit, session = chat
    asha, dsn, order = triage_data["asha"], triage_data["dsn"], triage_data["d07"]
    asha_session = str(uuid4())
    assert call_rpc(dsn, asha, asha_session, request_action("open"))["orders"] == []
    lookup = request_action("select_order", order_id=order, order_status="delivered")
    assert call_rpc(dsn, asha, asha_session, lookup)["status"] == "not_found"
    assert submit("select_order", order_id=order, order_status="delivered")["status"] == "ok"
    assert call_rpc(dsn, asha, session, None)["state"] is None
    denied = call_rpc(dsn, asha, session, request_action("select_issue", 1, issue="delivery_dispute"))
    assert denied["status"] == "not_found" and denied["state"] is None
    assert submit()["state"]["step"] == "issue"


def test_order_dispute_skips_lines_and_stale_action_cannot_erase_it(triage_data, chat):
    submit, _ = chat
    req_id = uuid4()
    first = submit("select_order", request_id=req_id, order_id=triage_data["d07"], order_status="delivered")
    result = submit("select_issue", 1, issue="delivery_dispute")
    assert result["state"]["step"] == "review" and result["state"]["selected_lines"] == []
    stale = submit("select_issue", 1, issue="missing_contents")
    assert stale["status"] == "stale" and stale["state"] == result["state"]
    retry = submit("select_order", request_id=req_id, order_id=triage_data["d07"], order_status="delivered")
    assert retry["outcome"] == first["outcome"] and retry["state"] == result["state"]
    collision = submit("select_order", request_id=req_id, order_id=triage_data["multi"], order_status="delivered")
    assert collision["status"] == "conflict" and collision["state"] == result["state"]
    another = submit("select_order", 2, order_id=triage_data["multi"], order_status="delivered")
    assert another["state"]["claim_id"] != first["state"]["claim_id"]
    assert another["state"]["revision"] == 3


def test_simultaneous_actions_and_retries_leave_one_outcome(triage_data, chat):
    submit, session = chat
    dsn, order = triage_data["dsn"], triage_data["d07"]
    same_request = uuid4()
    barrier = Barrier(3)

    def send(request_id):
        barrier.wait(timeout=5)
        return submit("select_order", request_id=request_id, order_id=order, order_status="delivered")

    with ThreadPoolExecutor(max_workers=3) as pool:
        a, b, other = list(pool.map(send, [same_request, same_request, uuid4()]))
    assert a == b
    assert {a["status"], other["status"]} == {"ok", "stale"}
    assert len({result["state"]["claim_id"] for result in (a, b, other)}) == 1
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM conversations WHERE session_id = %s", (session,))
        (conversation_id,) = cur.fetchone()
        cur.execute("SELECT count(*) FROM order_triage_claims WHERE conversation_id = %s", (conversation_id,))
        assert cur.fetchone() == (1,)
        cur.execute("SELECT count(*) FROM order_triage_requests WHERE conversation_id = %s", (conversation_id,))
        assert cur.fetchone() == (1,)

    simultaneous_retry = Barrier(2)
    issue_request = uuid4()

    def select_issue(_):
        simultaneous_retry.wait(timeout=5)
        return submit("select_issue", 1, request_id=issue_request, issue="delivery_dispute")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, repeat = list(pool.map(select_issue, range(2)))
    assert first == repeat
    assert first["outcome"] == {"claim_id": a["state"]["claim_id"], "revision": 2}


def test_changed_order_refreshes_options_and_quantity_draft(triage_data, chat):
    submit, _ = chat
    dsn, order = triage_data["dsn"], triage_data["d07"]
    submit("select_order", order_id=order, order_status="delivered")
    submit("select_issue", 1, issue="missing_contents")
    submit("select_lines", 2, lines=[{"line_id": triage_data["d07_buds"], "quantity": 1}])

    def set_status(status):
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("UPDATE orders SET status = %s WHERE id = %s", (status, order))

    set_status("refunded")
    try:
        response = submit("select_accessories", 3, lines=[{"line_id": triage_data["d07_buds"], "accessory": "Ear tips"}])
        assert response["status"] == "order_changed"
        state = response["state"]
        assert state["step"] == "issue" and state["order"]["status"] == "refunded"
        assert state["selected_lines"] == [] and state["revision"] == 4
        assert [item["id"] for item in state["issues"]] == ["order_status"]
        assert submit()["state"] == state
        assert submit("select_issue", 4, issue="missing_contents")["status"] == "invalid"
        late = submit("select_order", 4, order_id=order, order_status="delivered")
        assert late["status"] == "order_changed"
        assert late["state"]["issues"] == state["issues"]
    finally:
        set_status("delivered")


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_tables_and_rpc_are_service_only(triage_data, role):
    with closing(psycopg2.connect(triage_data["dsn"])) as conn, conn, conn.cursor() as cur:
        cur.execute(
            "SELECT has_table_privilege(%s, 'order_triage_claims', 'SELECT'), "
            "has_table_privilege(%s, 'order_triage_requests', 'SELECT'), "
            "has_table_privilege(%s, 'order_delivery_disputes', 'SELECT'), "
            "has_function_privilege(%s, 'order_triage(bigint,text,uuid,bigint,jsonb)', 'EXECUTE'), "
            "has_function_privilege(%s, 'load_claim_assessment(bigint,uuid)', 'EXECUTE')",
            (role, role, role, role, role),
        )
        assert cur.fetchone() == (False, False, False, False, False)


@pytest.fixture
def dispute_order(triage_data):
    dsn, owner = triage_data["dsn"], triage_data["mira"]
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute(
                """INSERT INTO orders (customer_id, product_id, order_date, status, shipped_at, delivered_at)
                   SELECT customer_id, product_id, order_date, status, shipped_at, delivered_at FROM orders
                   WHERE id = %s RETURNING id""",
                (triage_data["d07"],),
            )
            order, = cur.fetchone()
        try:
            yield dsn, owner, order
        finally:
            with conn:
                cur.execute("DELETE FROM tickets WHERE order_id = %s", (order,))
                cur.execute("DELETE FROM orders WHERE id = %s", (order,))


def dispute_chat(dsn, owner, order):
    session = str(uuid4())
    assert call_rpc(dsn, owner, session, request_action(
        "select_order", order_id=order, order_status="delivered",
    ))["status"] == "ok"
    state = call_rpc(dsn, owner, session, request_action(
        "select_issue", 1, issue="delivery_dispute",
    ))["state"]
    assert state["delivery_resolution"] in ("awaiting_customer", "investigation", "customer_received")
    assert state["step"] == "review" and state["selected_lines"] == []
    return session, state


def resolution_request(state, outcome, key=None):
    return request_action("resolve_delivery_dispute", state["revision"], key,
                          claim_id=state["claim_id"], outcome=outcome)


def test_investigation_reuses_one_ticket_and_receipt_closes_only_that_handoff(dispute_order):
    dsn, owner, order = dispute_order
    session, state = dispute_chat(dsn, owner, order)
    request = resolution_request(state, "investigation")
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        with conn:
            cur.execute("""INSERT INTO tickets (customer_id, order_id, subject, description, status)
                           VALUES (%s, %s, 'Unrelated', 'Existing issue', 'in_progress') RETURNING id""",
                        (owner, order))
            unrelated, = cur.fetchone()
            cur.execute("UPDATE conversations SET ticket_id = %s, escalated = TRUE WHERE session_id = %s",
                        (unrelated, session))
            cur.execute("""INSERT INTO pending_handoffs
                           (customer_id, client_request_id, session_id, ticket_id, handoff_request_id)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (owner, str(uuid4()), session, unrelated, str(uuid4())))
        first = call_rpc(dsn, owner, session, request)
        assert call_rpc(dsn, owner, session, request) == first
        assert first["state"]["delivery_resolution"] == "investigation"
        assert "ticket_id" not in first["state"]
        assert call_rpc(dsn, owner, session, None)["state"] == first["state"]
        second_session, second_state = dispute_chat(dsn, owner, order)
        assert second_state["delivery_resolution"] == "investigation"
        repeated = call_rpc(dsn, owner, second_session, resolution_request(second_state, "investigation"))
        assert repeated["state"]["delivery_resolution"] == "investigation"
        with conn:
            cur.execute("SELECT ticket_id, origin_claim_id FROM order_delivery_disputes WHERE order_id = %s", (order,))
            ticket, claim = cur.fetchone()
            assert claim == state["claim_id"] and ticket != unrelated
            cur.execute("SELECT status FROM tickets WHERE id = %s", (ticket,))
            assert cur.fetchone() == ("escalated",)

        received = resolution_request(second_state, "customer_received")
        result = call_rpc(dsn, owner, second_session, received)
        assert call_rpc(dsn, owner, second_session, received) == result
        for replay in (request, resolution_request(state, "investigation")):
            assert call_rpc(dsn, owner, session, replay)["state"]["delivery_resolution"] == "customer_received"
        assert call_rpc(dsn, owner, session, None)["state"]["delivery_resolution"] == "customer_received"
        with conn:
            cur.execute("SELECT id, status, description FROM tickets WHERE order_id = %s ORDER BY id", (order,))
            original, investigation = cur.fetchall()
            assert original == (unrelated, "in_progress", "Existing issue")
            assert investigation[:2] == (ticket, "closed")
            assert investigation[2].count("The customer confirmed the parcel arrived.") == 1
            cur.execute("SELECT ticket_id, completed_at IS NOT NULL FROM pending_handoffs "
                        "WHERE session_id = %s ORDER BY ticket_id", (session,))
            assert cur.fetchall() == [(unrelated, False), (ticket, True)]
            cur.execute("SELECT ticket_id, escalated, ended_at FROM conversations WHERE session_id = %s", (session,))
            assert cur.fetchone() == (unrelated, True, None)


def test_opposite_decisions_in_two_chats_leave_receipt_terminal(dispute_order):
    dsn, owner, order = dispute_order
    sessions = [dispute_chat(dsn, owner, order) for _ in range(2)]
    barrier = Barrier(2)

    def choose(index):
        session, state = sessions[index]
        request = resolution_request(state, ("investigation", "customer_received")[index])
        barrier.wait(timeout=5)
        return call_rpc(dsn, owner, session, request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        requested, received = list(pool.map(choose, range(2)))
    assert requested["state"]["delivery_resolution"] in ("investigation", "customer_received")
    assert received["state"]["delivery_resolution"] == "customer_received"
    for session, state in sessions:
        delayed = call_rpc(dsn, owner, session, resolution_request(state, "investigation"))
        assert delayed["state"]["delivery_resolution"] == "customer_received"
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT status FROM order_delivery_disputes WHERE order_id = %s", (order,))
        assert cur.fetchall() == [("customer_received",)]
        cur.execute("SELECT status FROM tickets WHERE order_id = %s", (order,))
        assert cur.fetchall() == ([("closed",)] if requested["state"]["delivery_resolution"] == "investigation" else [])


def test_dispute_rejects_another_owner_and_rechecks_delivery_state(triage_data, dispute_order):
    dsn, owner, order = dispute_order
    session, state = dispute_chat(dsn, owner, order)
    for choice in ("investigation", "customer_received"):
        denied = call_rpc(dsn, triage_data["asha"], session, resolution_request(state, choice))
        assert denied == {"status": "not_found", "message": "Chat unavailable.", "state": None}
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE orders SET status = 'shipped', delivered_at = NULL WHERE id = %s", (order,))
    for choice in ("investigation", "customer_received"):
        changed = call_rpc(dsn, owner, session, resolution_request(state, choice))
        assert changed["status"] == "order_changed"
        assert changed["state"]["order"]["status"] == "shipped"
        assert changed["state"]["delivery_resolution"] == "awaiting_customer"
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM tickets WHERE order_id = %s", (order,))
        assert cur.fetchall() == []
        cur.execute("SELECT status FROM order_delivery_disputes WHERE order_id = %s", (order,))
        assert cur.fetchall() == []
