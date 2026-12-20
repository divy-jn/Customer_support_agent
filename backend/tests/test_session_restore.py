from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from app.main import app
from app.persistence.session import SaveResult, SessionStore
from app.websocket import chat_handler
from tests.test_claim_photos import _auth


@pytest.mark.asyncio
async def test_cache_loss_never_revives_an_actionable_approval_from_transcript(monkeypatch):
    store = chat_handler.session_store
    monkeypatch.setattr(store, "get_session", AsyncMock(return_value=None))
    create = AsyncMock(return_value=SaveResult.SUCCESS)
    monkeypatch.setattr(store, "create_session_if_absent", create)
    stale = [{"role": "agent", "content": status, "approval": {"status": status}}
             for status in ("pending", "ambiguous", "executing")]
    completed = {"role": "agent", "content": "receipt", "approval": {"status": "succeeded"}}
    transcript = stale + [None, {"role": "system", "content": "internal"}, completed]
    session = await chat_handler._get_session(
        "synthetic-session", 7, persisted={"customer_id": 7, "session_revision": 12, "transcript": transcript},
    )

    assert session["pending_approval"] is None
    history = session["conversation_history"]
    assert [entry["content"] for entry in history] == ["pending", "ambiguous", "executing", "receipt"]
    assert all("approval" not in entry for entry in history[:3])
    assert history[-1] == completed
    assert all("approval" in entry for entry in stale)
    assert create.call_args.args[1] is session


def test_websocket_reopens_only_the_owners_saved_messages(monkeypatch):
    sid = str(uuid4())
    saved = [{"role": "customer", "content": "Where is my parcel?"}]
    db = Mock()
    db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{
        "customer_id": 7, "session_revision": 4, "transcript": saved,
    }]
    monkeypatch.setattr("app.tools.supabase", db)
    monkeypatch.setattr("app.persistence.session.redis_client", None)
    monkeypatch.setattr(chat_handler, "session_store", SessionStore())
    monkeypatch.setattr(chat_handler, "order_triage", Mock(return_value=None))
    monkeypatch.setattr(chat_handler.approval_recovery, "restore", Mock())
    client = TestClient(app)

    def connect(owner):
        token = _auth(owner)["Authorization"].split()[1]
        return client.websocket_connect(f"/ws/chat/{sid}?token={token}")

    with pytest.raises(WebSocketDisconnect) as rejected:
        with connect(8):
            pytest.fail("Another customer reopened the conversation")
    assert rejected.value.code == 1008
    with connect(7) as socket:
        welcome = socket.receive_json()
        assert welcome["session_id"] == sid
        assert welcome["history"] == saved
