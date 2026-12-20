"""Regression cases for order outcomes, ticket availability and chat delivery."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import tools, routes
from app.agents import grounded_response, order_agent
from app.agents.approval_service import create_pending_approval, execute_approved_action
from app.websocket.connection import ConnectionManager


def proposal():
    return create_pending_approval(action="cancel_order", params={"order_id": 123},
                                   customer_id=7, session_id="sample", message="Cancel #123?")


@pytest.fixture
def db(monkeypatch):
    client = MagicMock()
    query = client.table.return_value.select.return_value.eq.return_value
    query.execute.return_value.data = [{"customer_id": 7}]
    query.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(tools, "supabase", client)
    return client


async def test_late_commit_does_not_report_failure(db, monkeypatch):
    release = threading.Event()
    committed = threading.Event()

    def delayed_commit(**kwargs):
        release.wait(3)
        committed.set()
        return '{"status":"success"}'

    monkeypatch.setattr(tools, "cancel_order", delayed_commit)
    monkeypatch.setattr(tools, "track_order", lambda **kw: '{"status":"active"}')
    try:
        result = await execute_approved_action(proposal(), 7, "sample", timeout_seconds=0.1,
                                               cancellation={"reason": "mistake"})
    finally:
        release.set()
    assert await asyncio.to_thread(committed.wait, 2)
    assert result.is_uncertain


@pytest.mark.parametrize("target,action,success", [
    ("123", "cancel_order", True), ("124", "cancel_order", False), ("123", "create_ticket", False),
])
async def test_lost_response_checks_matching_terminal_record(db, target, action, success):
    query = db.table.return_value.select.return_value.eq.return_value.eq.return_value
    query.execute.return_value.data = [{"operation_type": action, "canonical_target": target,
                                        "terminal_result": {"status": "success"}}]
    db.rpc.return_value.execute.side_effect = ConnectionError("response lost")
    result = await execute_approved_action(proposal(), 7, "sample", cancellation={"reason": "mistake"})
    assert result.success == success
    assert result.is_uncertain != success
    assert db.rpc.call_count == 1


def test_transient_read_retries(db):
    query = db.table.return_value.select.return_value.eq.return_value.execute
    query.side_effect = [ConnectionError("temporary"), SimpleNamespace(data=[{"customer_id": 7, "status": "active"}])]
    assert json.loads(tools.track_order(123, 7))["status"] == "active"
    assert query.call_count == 2


def test_ticket_failure_is_not_a_missing_ticket(db):
    db.table.side_effect = RuntimeError("outage")
    for get in (lambda: routes.get_ticket_detail(123, auth_user={"role": "agent"}), routes.list_tickets):
        with pytest.raises(HTTPException) as exc:
            get()
        assert exc.value.status_code == 503


async def test_two_tabs_receive_replies_and_one_can_close():
    manager = ConnectionManager()
    old, new = AsyncMock(), AsyncMock()
    await manager.connect_customer(old, "sample")
    await manager.connect_customer(new, "sample")
    try:
        await manager.send_personal_message({"message": "one"}, "sample")
        manager.disconnect_customer("sample", new)
        await manager.send_personal_message({"message": "two"}, "sample")
        assert old.send_text.await_count == 2
        assert new.send_text.await_count == 1
    finally:
        manager.disconnect_customer("sample", old)


async def test_order_facts_override_model(monkeypatch):
    llm = SimpleNamespace(model_id="test", ainvoke=AsyncMock(return_value=SimpleNamespace(
        content="Order #123 was delivered on 9 December 2026.", tool_calls=[])))
    monkeypatch.setattr(grounded_response, "get_llm", lambda **kwargs: llm)
    monkeypatch.setattr(order_agent, "track_order", lambda *args: json.dumps(
        {"id": 123, "customer_id": 7, "status": "active", "delivered_at": None}))
    result = await order_agent.handle_order_request({"customer_id": 7, "intent": "order_tracking",
                                                     "message": "Where is order #123?"})
    assert "active" in result["response"] and "delivered" not in result["response"]


@pytest.mark.parametrize("reason", [None, "other", "unknown"])
def test_missing_or_invalid_reason_cannot_reach_rpc(db, reason):
    result = json.loads(tools.cancel_order(123, 7, str(uuid4()), reason=reason))
    assert "error" in result
    db.rpc.assert_not_called()


async def test_payment_amount_is_from_ledger(monkeypatch):
    from app.agents import payment_agent
    monkeypatch.setattr(payment_agent, "get_payment_record", lambda *_: json.dumps({
        "customer_id": 7, "order_id": 123, "status": "captured", "amount": "3456.50", "currency": "INR",
    }))
    reply = await payment_agent.handle_payment_request(
        {"intent": "billing_issue", "message": "Was I charged 9000 for order #123?", "customer_id": 7})
    assert "INR 3,456.50" in reply["response"] and "9000" not in reply["response"]


@pytest.mark.parametrize("verified", [True, False])
async def test_restart_recovers_without_repeating_mutation(monkeypatch, verified):
    from app import approval_recovery as recovery
    from app.agents.approval_service import ApprovalExecutionResult, ApprovalStatus
    approval = proposal().model_dump(mode="json")
    recovery.reserve(approval)
    recovery.finish(approval["operation_key"], True)
    history = []
    recovery.restore("sample", 8, history)
    assert history == []
    recovery.restore("sample", 7, history)
    assert history[-1]["approval"]["status"] == "uncertain"
    terminal = ApprovalExecutionResult(
        action="cancel_order", operation_key=approval["operation_key"], success=True,
        status=ApprovalStatus.SUCCEEDED, response_text="Order #123 has been cancelled")
    reconcile = AsyncMock(return_value=terminal if verified else None)
    ticket = MagicMock(side_effect=['{"error":"response lost"}', '{"status":"success","ticket_id":54}'])
    monkeypatch.setattr(recovery, "reconcile_uncertain_operation", reconcile)
    monkeypatch.setattr(recovery, "create_ticket", ticket)
    notify = AsyncMock()
    monkeypatch.setattr("app.websocket.chat_handler.publish_receipt", notify)
    for attempt in range(4):
        with recovery._store() as db:
            db.execute("UPDATE recovery SET due=0")
        await recovery.run_once()
        if attempt < 2:
            ticket.assert_not_called()
    notify.assert_awaited_once()
    assert reconcile.await_args.args[0].operation_key == approval["operation_key"]
    if verified:
        ticket.assert_not_called()
    else:
        assert ticket.call_count == 2
        assert ticket.call_args_list[0] == ticket.call_args_list[1]
        assert ticket.call_args.kwargs["order_id"] == 123
    recovery.restore("sample", 7, history)
    recovery.restore("sample", 7, history)
    assert len(history) == 2
    assert history[-1]["approval"]["status"] == ("succeeded" if verified else "review")
    assert history[-1]["approval"]["authoritative"] == verified
