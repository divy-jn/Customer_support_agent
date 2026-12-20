"""Staff chat transport. Persist takeover and release before broadcasting mode changes."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from uuid import UUID, uuid4

from fastapi import WebSocketDisconnect

from app.models import EscalationLifecycleStatus

logger = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _set_mode(mode):
    def apply(session):
        if session.get("mode") == mode:
            return False
        session["mode"] = mode
        return True
    return apply


class AgentChannel:
    def __init__(self, socket, session_id, manager, load, mutate):
        self.socket = socket
        self.session_id = session_id
        self.manager = manager
        self.load = load
        self.mutate = mutate

    async def error(self, message):
        await self.socket.send_text(json.dumps({"type": "error", "message": message, "timestamp": _now()}))

    async def broadcast(self, frame):
        await self.manager.send_personal_message(frame, self.session_id)
        await self.manager.broadcast_to_agents(frame, self.session_id)

    async def run(self):
        await self.manager.connect_agent(self.socket, self.session_id)
        try:
            session = await self.session_state()
            await self.socket.send_text(json.dumps({
                "type": "session_state", "session_id": self.session_id,
                "conversation_history": session.get("conversation_history", []),
                "customer_id": session.get("customer_id"), "mode": session.get("mode", "ai"),
            }))
            while True:
                try:
                    raw = await self.socket.receive_text()
                except RuntimeError:
                    break
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue
                kind = data.get("type")
                if kind == "agent_message":
                    await self.reply(data)
                elif kind in ("takeover", "release"):
                    await self.transition(kind, data)
        except WebSocketDisconnect:
            pass
        finally:
            self.manager.disconnect_agent(self.socket, self.session_id)

    async def session_state(self):
        from app.persistence.escalation import ensure_durable_escalation_state

        session = await self.load(self.session_id)
        owner = session.get("customer_id")
        if owner and session.get("mode") != "human":
            try:
                state = await asyncio.to_thread(ensure_durable_escalation_state, self.session_id, owner)
                if state == EscalationLifecycleStatus.ACTIVE:
                    session, _ = await self.mutate(self.session_id, _set_mode("human"), customer_id=owner)
            except Exception as exc:
                logger.warning("Could not restore agent chat mode (%s)", type(exc).__name__)
        return session

    async def reply(self, data):
        session = await self.session_state()
        takeover_required = "Take over the conversation before sending a human-agent reply."
        if session.get("mode") != "human":
            return await self.error(takeover_required)
        message = data.get("message")
        if not isinstance(message, str) or not message.strip():
            return
        raw_id = data.get("client_message_id")
        try:
            message_id = str(uuid4() if raw_id is None else UUID(raw_id))
        except (ValueError, TypeError, AttributeError):
            return await self.error("Invalid message ID. Please try again.")
        fields = {
            "timestamp": _now(), "agent_name": data.get("agent_name", "Support Agent"), "message_id": message_id,
        }

        def append(current):
            history = current["conversation_history"]
            if current.get("mode") != "human" or any(
                item.get("human_agent") and item.get("message_id") == message_id for item in history
            ):
                return False
            history.append({"role": "agent", "content": message.strip(), "human_agent": True, **fields})
            return True

        session, saved = await self.mutate(self.session_id, append, customer_id=session.get("customer_id"))
        if saved:
            await self.broadcast({
                "type": "human_message", "session_id": self.session_id, "message": message.strip(), **fields,
            })
        elif session.get("mode") != "human":
            await self.error(takeover_required)

    async def owner(self, session):
        if session.get("customer_id"):
            return session["customer_id"]
        from app.tools import supabase

        row = await asyncio.to_thread(
            supabase.table("session_escalation_state").select("customer_id").eq("session_id", self.session_id).execute
        )
        return row.data[0].get("customer_id") if row.data else None

    async def transition(self, kind, data):
        from app.escalation.service import EscalationService, ReleaseRequest, IdempotencyConflict

        takeover = kind == "takeover"
        request_id = data.get("client_request_id")
        if not request_id:
            return await self.error("Takeover requires a valid request ID and customer session." if takeover
                                    else "Missing client_request_id for release.")
        try:
            session = await self.load(self.session_id)
            owner = await self.owner(session)
            if not owner:
                return await self.error("Takeover requires a valid request ID and customer session." if takeover
                                        else "No customer_id associated with session.")
            request_id = UUID(request_id)
            if takeover:
                if not await self.take_over(owner, request_id, session):
                    return
            else:
                request = ReleaseRequest(customer_id=owner, session_id=self.session_id, client_request_id=request_id)
                result = await asyncio.to_thread(EscalationService.release_session, request)
                if result.status != "success":
                    return await self.error("Could not release this conversation. Please retry.")

            mode = "human" if takeover else "ai"
            await self.mutate(self.session_id, _set_mode(mode), customer_id=owner)
            await self.broadcast({
                "type": "mode_change", "mode": mode,
                "agent_name": data.get("agent_name", "Support Agent" if takeover else "AI Assistant"),
                "timestamp": _now(),
            })
        except IdempotencyConflict:
            # A conflicting request ID provides no evidence that the mode changed.
            await self.error("This request ID was already used. Refresh the conversation and try again.")
        except Exception as exc:
            logger.error("Agent %s failed (%s)", kind, type(exc).__name__)
            await self.error("Could not take over this conversation. Please retry." if takeover
                             else "Could not release this conversation. Please retry.")

    async def take_over(self, owner, request_id, session):
        from app.escalation.service import EscalationService, EscalationRequest
        from app.persistence.escalation import ensure_durable_escalation_state

        state = await asyncio.to_thread(ensure_durable_escalation_state, self.session_id, owner)
        if state == EscalationLifecycleStatus.ACTIVE:
            return True
        last_message = next((item.get("content", "") for item in reversed(session.get("conversation_history", []))
                             if item.get("role") == "customer"), "")
        request = EscalationRequest(
            customer_id=owner, session_id=self.session_id, client_request_id=request_id, sentiment="neutral",
            urgency="normal", last_message=last_message, customer_notification_required=False,
        )
        result = await asyncio.to_thread(EscalationService.escalate_session, request)
        if not (result.is_success or result.status == "bypassed"):
            await self.error("Could not persist takeover. Please retry.")
            return False
        try:
            from app.email_service import send_escalation_email
            await asyncio.to_thread(
                send_escalation_email, customer_email=None, customer_name=None, session_id=self.session_id,
                reason="Human agent takeover", sentiment="neutral", urgency="normal",
            )
        except Exception as exc:
            logger.warning("Escalation email dispatch skipped (%s)", type(exc).__name__)
        return True
