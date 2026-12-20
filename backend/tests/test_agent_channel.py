"""Run both socket handlers on one event loop with bounded reads and no remote I/O."""

import asyncio
from contextlib import asynccontextmanager
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect

from app import tools
from app.escalation.service import EscalationResult, EscalationService, IdempotencyConflict, ReleaseResult
from app.models import EscalationLifecycleStatus
from app.persistence import session as sessions
from app.websocket import chat_handler
from app.websocket.connection import ConnectionManager


class Socket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()

    async def accept(self):
        pass

    async def receive_text(self):
        data = await self.incoming.get()
        if data is None:
            raise WebSocketDisconnect()
        return json.dumps(data)

    async def send_text(self, raw):
        await self.send_json(json.loads(raw))

    async def send_json(self, data):
        self.outgoing.put_nowait(data)

    def send(self, **frame):
        self.incoming.put_nowait(frame)

    async def read(self, kind):
        frame = await asyncio.wait_for(self.outgoing.get(), timeout=3)
        assert frame["type"] == kind, frame
        return frame


@asynccontextmanager
async def conversation(monkeypatch):
    session_id = str(uuid4())
    customer, agent = Socket(), Socket()
    monkeypatch.setattr(sessions, "redis_client", None)
    monkeypatch.setattr(chat_handler, "session_store", sessions.SessionStore())
    monkeypatch.setattr(chat_handler, "manager", ConnectionManager())
    monkeypatch.setattr(chat_handler, "transcript_writer", Mock(running=False))
    monkeypatch.setattr(chat_handler, "get_pending_handoff", lambda *_: None)
    monkeypatch.setattr(chat_handler.approval_recovery, "restore", lambda *_: None)
    db = Mock()
    db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(tools, "supabase", db)
    state = Mock(return_value=EscalationLifecycleStatus.NONE)
    monkeypatch.setattr("app.persistence.escalation.ensure_durable_escalation_state", state)
    email = Mock()
    monkeypatch.setattr("app.email_service.send_escalation_email", email)

    def escalate(request):
        state.return_value = EscalationLifecycleStatus.ACTIVE
        return EscalationResult(status="success", message="OK", session_id=session_id)

    monkeypatch.setattr(EscalationService, "escalate_session", escalate)
    tasks = [asyncio.create_task(chat_handler.handle_customer_ws(customer, session_id, 137))]
    try:
        assert (await customer.read("system"))["mode"] == "ai"
        tasks.append(asyncio.create_task(chat_handler.handle_agent_ws(agent, session_id)))
        assert (await agent.read("session_state"))["mode"] == "ai"
        yield session_id, customer, agent, email
    finally:
        for socket in (customer, agent):
            socket.incoming.put_nowait(None)
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=4)


@pytest.mark.asyncio
async def test_failed_durable_takeover_does_not_mutate_mode(monkeypatch):
    async with conversation(monkeypatch) as (sid, customer, agent, email):
        failed = EscalationResult(status="error", message="internal detail", session_id=sid)
        monkeypatch.setattr(EscalationService, "escalate_session", Mock(return_value=failed))
        agent.send(type="takeover", client_request_id=str(uuid4()))
        assert "internal detail" not in (await agent.read("error"))["message"]
        agent.send(type="agent_message", message="Hello")
        assert "Take over" in (await agent.read("error"))["message"]
        assert (await chat_handler._get_session(sid))["mode"] == "ai"
        assert customer.outgoing.empty()
        email.assert_not_called()


@pytest.mark.asyncio
async def test_agent_takeover_and_release(monkeypatch):
    async with conversation(monkeypatch) as (sid, customer, agent, email):
        release = Mock(side_effect=[
            IdempotencyConflict("duplicate", {}),
            ReleaseResult(status="success", session_id=sid, message="OK"),
        ])
        monkeypatch.setattr(EscalationService, "release_session", release)
        agent.send(type="takeover", client_request_id=str(uuid4()))
        for socket in (agent, customer):
            assert (await socket.read("mode_change"))["mode"] == "human"
        email.assert_called_once()
        customer.send(message="Hello human", client_request_id=str(uuid4()))
        assert (await agent.read("customer_message"))["message"] == "Hello human"
        message_id = str(uuid4())
        for _ in range(2):
            agent.send(type="agent_message", message="Hello customer", client_message_id=message_id)
        for socket in (customer, agent):
            assert (await socket.read("human_message"))["message_id"] == message_id
        agent.send(type="release", client_request_id=str(uuid4()))
        assert "already used" in (await agent.read("error"))["message"]
        assert (await chat_handler._get_session(sid))["mode"] == "human"
        assert customer.outgoing.empty()
        agent.send(type="release", client_request_id=str(uuid4()))
        for socket in (customer, agent):
            assert (await socket.read("mode_change"))["mode"] == "ai"
        assert (await chat_handler._get_session(sid))["mode"] == "ai"
