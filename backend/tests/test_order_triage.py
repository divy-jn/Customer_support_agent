from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app import order_triage, tools
from app.order_triage import handle_triage_action
from scripts.generate_indian_dataset import generate_full_dataset


def request_action(kind, revision=0, request_id=None, **fields):
    return {
        "type": "order_triage",
        "client_request_id": str(request_id or uuid4()),
        "revision": revision,
        "action": {"kind": kind, **fields},
    }


@pytest.mark.parametrize("quantity", [0, -1, 1.5, 1.0, True, "1", 2**31])
def test_invalid_quantity_does_not_reach_database(monkeypatch, quantity):
    database = Mock()
    monkeypatch.setattr(tools, "supabase", database)
    response = handle_triage_action(3, "chat", request_action(
        "select_lines", 2, lines=[{"line_id": 9, "quantity": quantity}],
    ))
    assert response["status"] == "invalid"
    database.rpc.assert_not_called()


def test_action_uses_authenticated_identity_and_keeps_uuid(monkeypatch):
    database = Mock()
    database.rpc.return_value.execute.return_value = SimpleNamespace(data={"status": "ok"})
    monkeypatch.setattr(tools, "supabase", database)
    action = request_action("select_order", order_id=7, order_status="delivered")

    assert handle_triage_action(3, "chat", action) == {"status": "ok"}
    database.rpc.assert_called_once_with("order_triage", {
        "p_customer_id": 3, "p_session_id": "chat", "p_request_id": action["client_request_id"],
        "p_revision": 0, "p_action": action["action"],
    })
    assert handle_triage_action(1, "chat", {**action, "customer_id": 3})["status"] == "invalid"
    assert handle_triage_action(None, "chat", action)["status"] == "not_found"
    assert database.rpc.call_count == 1


@pytest.mark.parametrize(("order_id", "offset", "address_allowed", "explanation"), [
    pytest.param(1, timedelta(0), True, None, id="D01-eligible"),
    pytest.param(3, timedelta(0), False, "window has closed", id="D03-after-cutoff"),
    pytest.param(4, timedelta(0), False, "Processing has already started", id="D04-processing"),
    pytest.param(29, -timedelta(microseconds=1), True, None, id="D29-just-before-cutoff"),
    pytest.param(29, timedelta(0), False, "window has closed", id="D29-exact-cutoff"),
])
def test_pre_shipment_help_at_fixed_clock(monkeypatch, order_id, offset, address_allowed, explanation):
    seed_clock = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)
    order = generate_full_dataset(seed_clock)["orders"][order_id - 1]
    facts = {"status": order["status"]}
    for key in ("order_date", "processing_started_at", "shipped_at"):
        facts[key] = order[key].isoformat() if order[key] is not None else None

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz):
            return (seed_clock + offset).astimezone(tz)

    database = Mock()
    database.rpc.return_value.execute.return_value = SimpleNamespace(data={"status": "ok", "pre_shipment": facts})
    monkeypatch.setattr(tools, "supabase", database)
    monkeypatch.setattr(order_triage, "datetime", FixedClock)
    response = handle_triage_action(order["customer_id"], "chat", request_action(
        "select_issue", 1, issue="pre_shipment_help",
    ))

    assert response["status"] == "ok"
    assert "pre_shipment" not in response
    message = response["message"]
    assert "You can ask in chat for help cancelling this order." in message
    assert ("Contact support promptly to request a change" in message) is address_allowed
    assert "You can ask in chat to change" not in message
    if explanation is not None:
        assert explanation in message
        assert "less than 60 minutes" in message
        assert "Contact support if you need help with delivery." in message
