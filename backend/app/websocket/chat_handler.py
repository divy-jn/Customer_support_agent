"""
WebSocket Chat Handler — processes incoming customer messages
through the LangGraph pipeline and streams responses back.
"""

import uuid
import json
import asyncio
import logging
import time
import re
from datetime import datetime, timezone

from fastapi import WebSocket, WebSocketDisconnect, status

from app.config import settings
from app.chat_tracing import chat_tracing
from app.websocket.connection import manager
from app.agents.graph import customer_support_graph, AgentState
from app.agents.domain_graph import domain_support_graph
from app.agents.approval_service import (
    execute_approved_action,
    claim_pending_approval_in_session,
    ApprovalClaimOutcome,
    ApprovalExecutionResult,
)
from app.models import ApprovalStatus
from app.cancellation import Decision
from app import approval_recovery
from app.order_triage import handle_triage_action, order_triage
from app.email_service import send_escalation_email
from app.tools import complete_pending_handoff, get_pending_handoff, lookup_customer
from app.guardrails import validate_input, validate_output, get_rejection_message
from app.agents.response_composer import remove_unconfirmed_handoff_claims
from app.middleware.tracking import emit_workflow_turn

from app.persistence.session import session_store
from app.persistence.transcript import transcript_writer

logger = logging.getLogger(__name__)


async def _execute_cas(session_id: str, loader_fn, mutator_fn, retries: int) -> tuple[dict, bool]:
    from app.persistence.session import SaveResult
    for attempt in range(retries):
        session = await loader_fn()
        expected_revision = session.get("_session_revision", 1)
        
        should_save = mutator_fn(session)
        if not should_save:
            return session, False
            
        result = await session_store.save_session_conditional(session_id, session, expected_revision)
        
        if result == SaveResult.SUCCESS:
            transcript_writer.submit(session_id, session)
            return session, True
        elif result == SaveResult.MISSING:
            logger.error("Session missing during CAS mutation", extra={"session_id": session_id})
            raise RuntimeError(f"Session {session_id} missing")
            
        logger.warning(
            f"CAS conflict on session {session_id}, attempt {attempt+1}/{retries}", 
            extra={
                "session_id": session_id,
                "expected_revision": expected_revision,
                "retry_count": attempt + 1
            }
        )
                      
    logger.error("CAS conflict exhausted retries or retry disabled", extra={"session_id": session_id, "retry_count": retries})
    raise RuntimeError("Concurrency conflict: stale session data could not be saved safely.")


def _restore_transcript(transcript: list[dict]) -> list[dict]:
    """Keep historical receipts, dropping action cards without a live claim."""
    history = []
    for entry in transcript:
        approval = entry.get("approval")
        if isinstance(approval, dict) and (approval.get("status") or "pending") in {
            "pending", "ambiguous", "executing",
        }:
            entry = dict(entry)
            entry.pop("approval")
        history.append(entry)
    return history


async def _get_session(
    session_id: str, authenticated_customer_id: int | None = None, *, persisted: dict | None = None,
) -> dict:
    """Retrieve an existing session or initialize a new one with the authenticated customer_id."""
    session = await session_store.get_session(session_id)
    if not session:
        # Initialize new session bounded to the authenticated customer
        new_session = {
            "session_id": session_id,
            "customer_id": authenticated_customer_id,
            "_session_revision": 1,
            "mode": "ai",
            "conversation_history": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
            "pending_approval": None,
            "workflow_state": {
                "active_domain": None,
                "state_revision": 1,
                "session_id": session_id,
                "customer_id": authenticated_customer_id,
                "turn_count": 0
            }
        }
        if persisted and persisted["customer_id"] == authenticated_customer_id:
            new_session["_session_revision"] = max(1, persisted.get("session_revision") or 0)
            new_session["conversation_history"] = _restore_transcript(persisted.get("transcript") or [])
            new_session["escalated"] = bool(persisted.get("escalated"))
            if persisted.get("started_at"):
                new_session["created_at"] = persisted["started_at"]
        from app.persistence.session import SaveResult
        res = await session_store.create_session_if_absent(session_id, new_session)
        if res == SaveResult.SUCCESS:
            return new_session
        
        # If it failed to create, it was created concurrently. Fall through to load it.
        session = await session_store.get_session(session_id)
        if not session:
            raise RuntimeError("Session creation race but session is missing")

    # Enforce session ownership
    if authenticated_customer_id is not None:
        if session.get("customer_id") is not None and session.get("customer_id") != authenticated_customer_id:
            raise ValueError(f"Session {session_id} belongs to a different customer.")
        if session.get("customer_id") is None:
            async def _load_raw():
                s = await session_store.get_session(session_id)
                if not s:
                    raise RuntimeError(f"Session {session_id} missing")
                # OWNERSHIP REVALIDATION AFTER RELOAD
                if s.get("customer_id") is not None and s.get("customer_id") != authenticated_customer_id:
                    raise ValueError(f"Session {session_id} belongs to a different customer.")
                return s
                
            def _init_customer(s):
                if s.get("customer_id") is not None:
                    return False
                s["customer_id"] = authenticated_customer_id
                return True
                
            session, _ = await _execute_cas(session_id, _load_raw, _init_customer, 3)
            
    return session



async def _mutate_session(session_id: str, mutator_fn, allow_retry: bool = True, customer_id: int | None = None) -> tuple[dict, bool]:
    MAX_CAS_RETRIES = 3
    retries = MAX_CAS_RETRIES if allow_retry else 1
    
    async def _load_fn():
        return await _get_session(session_id, customer_id)
        
    return await _execute_cas(session_id, _load_fn, mutator_fn, retries)


async def publish_receipt(session_id, customer_id, receipt):
    if not await session_store.get_session(session_id):
        return  # A reconnect restores this receipt directly from the spool.

    def append(s):
        if any(m.get("message_id") == receipt["message_id"] for m in s["conversation_history"]):
            return False
        p = s.get("pending_approval") or {}
        if p.get("operation_key") == receipt["approval"]["operation_key"]:
            s.pop("pending_approval", None)
        s["conversation_history"].append(receipt)
        return True

    _, added = await _mutate_session(session_id, append, customer_id=customer_id)
    if added:
        await manager.send_personal_message({
            **receipt, "type": "agent_response", "message": receipt["content"], "agent_name": "Adi",
        }, session_id)


async def get_all_active_sessions() -> list:
    """Return sessions with a currently connected customer WebSocket."""
    connected_ids = list(manager.active_connections)
    sessions = await session_store.get_sessions(connected_ids)
    return [
        {**session, "session_id": session_id}
        for session_id, session in zip(connected_ids, sessions)
        if session and session_id in manager.active_connections
    ]


async def _confirm_graph_handoff(result, session_id, customer_id, client_request_id, message, *, handoff_id=None):
    from app.escalation.service import EscalationRequest, EscalationService

    ticket_id = result.get("guardian_ticket_id")
    workflow = result.get("workflow_state") or {}
    domain_state = workflow.get(f"{workflow.get('active_domain')}_state") or {}
    if not result.get("explicit_lookup_escalation"):
        ticket_id = ticket_id or domain_state.get("active_ticket_id")
    try:
        turn_id = uuid.UUID(client_request_id)
        request = EscalationRequest(
            customer_id=customer_id,
            session_id=session_id,
            client_request_id=handoff_id or (
                uuid.uuid5(turn_id, f"escalate_session:{session_id}")
                if result.get("guardian_action") == "create_ticket" else turn_id
            ),
            ticket_id=ticket_id,
            sentiment=result.get("sentiment", "negative"),
            urgency=result.get("urgency", "high"),
            last_message=message,
            customer_notification_required=True,
        )
        outcome = await asyncio.to_thread(EscalationService.escalate_session, request)
        if outcome.is_success or outcome.status == "bypassed":
            return True, None
        logger.warning("Handoff could not be confirmed for session %s: %s", session_id, outcome.status)
    except Exception:
        logger.exception("Handoff could not be confirmed for session %s", session_id)

    if result.get("guardian_action") == "create_ticket" and result.get("guardian_ticket_id"):
        return False, f"Ticket #{ticket_id} was created, but I couldn’t confirm the live handoff right now."
    if result.get("intent") in {"refund", "refund_request", "process_refund"}:
        return False, "A payment specialist needs to review this refund request. I couldn’t confirm the live handoff right now."
    return False, "I couldn’t confirm the live handoff right now. Please try again."


async def handle_customer_ws(websocket: WebSocket, session_id: str | None = None, authenticated_customer_id: int | None = None):
    """
    Main handler for customer WebSocket connections.
    Receives messages, processes them through LangGraph, and sends responses.
    """
    caller_supplied_session_id = session_id is not None
    if not session_id:
        session_id = str(uuid.uuid4())

    # A caller-supplied ID may refer to a persisted conversation that is not in
    # local/Redis session state. Verify ownership before connecting; if the
    # authoritative lookup is unavailable, fail closed rather than recreating
    # the session under the caller's identity. Fresh server-generated IDs do
    # not need this round-trip.
    persisted = None
    if authenticated_customer_id is not None and caller_supplied_session_id:
        # A cached session that already has an owner is itself an authoritative
        # session-store record. Reject a mismatch immediately, even if the DB is down.
        cached_session = await session_store.get_session(session_id)
        cached_owner = cached_session.get("customer_id") if cached_session else None
        if cached_owner is not None and cached_owner != authenticated_customer_id:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Session belongs to a different customer.",
            )
            return

        try:
            from app.tools import supabase
            res = await asyncio.to_thread(
                supabase.table("conversations")
                .select("customer_id,session_revision,transcript,escalated,started_at")
                .eq("session_id", session_id)
                .execute
            )
            persisted_rows = res.data or []
            if persisted_rows:
                persisted = persisted_rows[0]
                persisted_owner = persisted.get("customer_id")
                if persisted_owner is not None and persisted_owner != authenticated_customer_id:
                    await websocket.close(
                        code=status.WS_1008_POLICY_VIOLATION,
                        reason="Session belongs to a different customer.",
                    )
                    return
                if persisted_owner is None and cached_owner is None:
                    # Never let a customer claim a persisted conversation whose
                    # identity cannot be established, even if the row is legacy.
                    await websocket.close(
                        code=status.WS_1008_POLICY_VIOLATION,
                        reason="Session ownership could not be verified.",
                    )
                    return
            elif cached_session is not None and cached_owner is None:
                # Do not bind ownerless cached state that may include another
                # user's history merely because the persistent index has no row.
                await websocket.close(
                    code=status.WS_1008_POLICY_VIOLATION,
                    reason="Session ownership could not be verified.",
                )
                return
        except Exception:
            if cached_owner == authenticated_customer_id:
                logger.warning(
                    "Persistent session ownership lookup unavailable; relying on owner-bound session state",
                    extra={"session_id": session_id},
                )
            else:
                logger.exception(
                    "Persistent session ownership could not be verified; rejecting WebSocket",
                    extra={"session_id": session_id},
                )
                await websocket.close(
                    code=status.WS_1008_POLICY_VIOLATION,
                    reason="Session ownership could not be verified.",
                )
                return

    try:
        if persisted and persisted.get("session_revision") is not None:
            session = await _get_session(session_id, authenticated_customer_id, persisted=persisted)
        else:
            session = await _get_session(session_id, authenticated_customer_id)
    except ValueError as e:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=str(e))
        return

    await manager.connect_customer(websocket, session_id)

    customer_id = authenticated_customer_id
    if customer_id is not None and not session.get("customer_name"):
        try:
            from app.tools import supabase
            c_res = await asyncio.to_thread(
                supabase.table("customers").select("name").eq("id", customer_id).execute
            )
            if c_res.data and c_res.data[0].get("name"):
                cust_name = c_res.data[0]["name"]
                def _set_cust_name(s):
                    s["customer_name"] = cust_name
                    return True
                session, _ = await _mutate_session(session_id, _set_cust_name, allow_retry=True, customer_id=customer_id)
        except Exception as e:
            logger.warning(f"Could not load customer name for {customer_id}: {e}")

    history = list(session.get("conversation_history", []))
    try:
        await asyncio.to_thread(approval_recovery.restore, session_id, customer_id, history)
    except Exception:
        logger.exception("Could not restore approval receipts")
    pending_app = session.get("pending_approval")
    if pending_app and pending_app.get("status") == "pending":
        has_approval = bool(history and (history[-1].get("approval") or {}).get("approval_id") == pending_app.get("approval_id"))
        if not has_approval:
            history.append({
                "role": "agent",
                "content": pending_app.get("message") or "Confirmation required for your request.",
                "timestamp": pending_app.get("created_at") or datetime.now(timezone.utc).isoformat(),
                "approval": {
                    "approval_id": pending_app.get("approval_id"),
                    "action": pending_app.get("action"),
                    "params": pending_app.get("params"),
                    "status": "pending",
                    "message": pending_app.get("message"),
                }
            })

    # Send the claim with the session snapshot, outside the chat transcript.
    welcome = {
        "type": "system",
        "session_id": session_id,
        "mode": session.get("mode", "ai"),
        "message": "Hello! Welcome to our customer support. How can I help you today?",
        "agent_name": "Adi",
        "history": history,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if persisted and customer_id is not None and persisted.get("session_revision") is not None:
        try:
            triage = await asyncio.to_thread(order_triage, customer_id, session_id)
            if isinstance(triage, dict) and isinstance(triage.get("state"), dict):
                welcome["order_triage"] = triage
        except Exception:
            logger.warning("Order triage restoration unavailable", exc_info=True)
            welcome["order_triage"] = {"status": "unavailable", "message": "Order help could not be restored. Try opening it again."}
    if len(manager._tabs.get(session_id, ())) > 1:
        await websocket.send_json(welcome)
    else:
        await manager.send_personal_message(welcome, session_id)

    rate_limit_window = 60
    rate_limit_max = settings.ws_message_rate_limit

    try:
        while True:
            # Receive message from customer
            try:
                raw = await websocket.receive_text()
            except RuntimeError:
                logger.warning(f"WebSocket {session_id} receive_text failed (likely disconnected already).")
                break

            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"message": raw}
            if not isinstance(data, dict):
                continue
            is_triage = data.get("type") == "order_triage"

            # Limit by authenticated customer identity, not socket/session ID, so
            # reconnecting or opening another tab cannot reset the message budget.
            from app.websocket.rate_limiter import consume_customer_message
            rate_limit_identity = (
                f"customer:{customer_id}" if customer_id is not None else f"session:{session_id}"
            )
            allowed = await consume_customer_message(
                rate_limit_identity,
                limit=rate_limit_max,
                window_seconds=rate_limit_window,
            )
            if not allowed:
                await websocket.send_text(json.dumps({
                    "type": "order_triage" if is_triage else "error",
                    "message": "Rate limit exceeded. Please wait a moment before sending more messages."
                }))
                continue

            if is_triage:
                try:
                    result = await asyncio.to_thread(handle_triage_action, customer_id, session_id, data)
                except Exception:
                    logger.warning("Order triage action unavailable", exc_info=True)
                    result = {"status": "unavailable", "message": "Order help is temporarily unavailable. Try again."}
                # A second tab may now own the manager's session socket. Reply to the caller.
                await websocket.send_json({"type": "order_triage", **result})
                continue

            decision = None
            if data.get("type") == "approval_response":
                try:
                    decision = Decision.model_validate(data)
                except ValueError:
                    await websocket.send_json({"type": "error", "message": "Check the order and required details, then try again."})
                    continue
                message = f"{decision.decision.title()} {decision.action.replace('_', ' ')} for order #{decision.order_id}"
            else:
                message = data.get("message", "").strip()
            client_request_id = data.get("client_request_id")
            if not client_request_id:
                await manager.send_personal_message({
                    "type": "error",
                    "message": "Missing client_request_id in payload."
                }, session_id)
                continue

            customer_id = authenticated_customer_id

            if not message:
                continue

            if message.startswith("[System]"):
                # Ignore system messages sent incorrectly from older frontends
                continue

            # ── Input Guardrails ──
            guard_result = validate_input(message)
            if not guard_result.passed:
                rejection = get_rejection_message(guard_result)
                logger.warning(
                    f"Input blocked for session {session_id}",
                    extra={"violations": guard_result.violations, "risk_score": guard_result.risk_score},
                )
                await manager.send_personal_message({
                    "type": "agent_response",
                    "message": rejection,
                    "agent_name": "Adi",
                    "escalated": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)
                continue

            # Use sanitized message (PII redacted for logging)
            sanitized_message = guard_result.sanitized_text

            pending_handoff = None
            request_uuid = None
            if customer_id and isinstance(client_request_id, str):
                try:
                    request_uuid = str(uuid.UUID(client_request_id))
                except ValueError:
                    pass
            if request_uuid and not decision:
                try:
                    pending_handoff = await asyncio.to_thread(get_pending_handoff, customer_id, request_uuid)
                except Exception:
                    logger.exception("Pending handoff lookup failed for session %s", session_id)
                    await manager.send_personal_message({
                        "type": "error",
                        "message": "I couldn't verify your request right now. Please try again.",
                    }, session_id)
                    continue

            if pending_handoff and (
                pending_handoff["session_id"] != session_id or pending_handoff["payload"]["message"] != message
            ):
                await manager.send_personal_message({
                    "type": "error",
                    "message": "This request ID is already associated with another turn.",
                }, session_id)
                continue

            def _append_customer(s):
                if any(msg.get("client_request_id") == client_request_id for msg in s["conversation_history"]):
                    return False
                s["conversation_history"].append({
                    "client_request_id": client_request_id,
                    "role": "customer",
                    "content": message,
                    "sanitized": sanitized_message,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "pii_detected": guard_result.pii_detected,
                })
                return True
            if decision:
                session = await _get_session(session_id, customer_id)
            elif not pending_handoff:
                session, added = await _mutate_session(
                    session_id, _append_customer, allow_retry=True, customer_id=customer_id,
                )
                if not added:
                    await websocket.send_json({"type": "error", "message": "This message was already received."})
                    continue
                await manager.send_to_tabs({
                    "type": "customer_message", "message": message,
                    "client_request_id": client_request_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id, exclude=websocket)

            # Broadcast to monitoring agents
            await manager.broadcast_to_agents({
                "type": "customer_message",
                "session_id": session_id,
                "customer_id": customer_id,
                "message": message,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }, session_id)

            # ── 1. Durable state is authoritative BEFORE routing ──
            try:
                from app.persistence.escalation import ensure_durable_escalation_state
                from app.models import EscalationLifecycleStatus
                
                if customer_id is None:
                    durable_status = EscalationLifecycleStatus.NONE
                else:
                    durable_status = await asyncio.to_thread(
                        ensure_durable_escalation_state,
                        session_id,
                        customer_id
                    )
                
                expected_mode = "human" if durable_status == EscalationLifecycleStatus.ACTIVE else "ai"
                
                if session.get("mode") != expected_mode:
                    logger.warning(
                        f"Stale Redis mode detected for {session_id}. "
                        f"Postgres: {durable_status.value}, Redis: {session.get('mode')}. "
                        f"Repairing Redis to {expected_mode}."
                    )
                    
                    def _repair_mode(s):
                        if s.get("mode") != expected_mode:
                            s["mode"] = expected_mode
                            return True
                        return False
                        
                    session, _ = await _mutate_session(session_id, _repair_mode, allow_retry=True, customer_id=customer_id)
            except Exception as e:
                logger.error(f"Failed to load durable escalation state for session {session_id}: {e}")
                await manager.send_personal_message({
                    "type": "error",
                    "message": "I'm experiencing a technical issue verifying session state. Please try again.",
                    "agent_name": "System",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)
                continue

            # If human agent has taken over, do NOT run ANY AI logic
            if session.get("mode") == "human" and not pending_handoff:
                if decision:
                    await websocket.send_json({"type": "error", "message": "A support agent is handling this chat. No action submitted."})
                continue

            # Check if this is an approval response for a pending action
            pending = None if pending_handoff else session.get("pending_approval")
            clean_msg = message.lower().strip()
            pending_action = pending.get("action") if pending else None
            pending_domain = "order" if pending_action == "cancel_order" else "payment" if pending_action == "process_refund" else None
            ws_state = session.get("workflow_state") or {}
            active_domain = ws_state.get("active_domain")

            if decision and (not decision.matches(pending) or pending.get("status") != "pending"):
                await websocket.send_json({
                    "type": "agent_response",
                    "message": "This action is already being processed or has already been completed.",
                    "approval": {"approval_id": decision.approval_id, "action": decision.action,
                                 "params": {"order_id": decision.order_id}, "status": "already_claimed"},
                })
                continue

            if pending and not decision and pending.get("status") == "pending" and re.match(
                r"^(yes|yep|yeah|ok|okay|confirm|sure|proceed|go ahead|do it)\b", clean_msg
            ):
                action_desc = "cancellation" if pending_action == "cancel_order" else "refund"
                order_ref = pending.get("params", {}).get("order_id")
                clarification_msg = (
                    f"You have a pending {action_desc} request for order #{order_ref}. "
                    "Use the buttons below to make your choice. No changes have been made."
                )
                emit_workflow_turn({
                    "session_id": session_id,
                    "customer_id": customer_id,
                    "architecture_mode": settings.agent_architecture_mode,
                    "outcome": "clarification_requested",
                    "approval_id": pending.get("approval_id"),
                    "approval_action": pending.get("action"),
                    "approval_status": "pending",
                    "pending_approval": True,
                    "escalated": False,
                })
                await manager.send_personal_message({
                    "type": "agent_response",
                    "message": clarification_msg,
                    "approval": {
                        "approval_id": pending.get("approval_id"),
                        "action": pending.get("action"),
                        "params": pending.get("params"),
                        "status": "ambiguous",
                    },
                    "agent_name": "Adi",
                    "escalated": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)
                continue

            if pending and decision and decision.decision == "reject":
                # Customer cancelled the pending action
                def _approve_reject(s):
                    p = s.get("pending_approval")
                    if s.get("mode") == "human" or not decision.matches(p) or p.get("status") != "pending":
                        return False
                    s.pop("pending_approval", None)
                    s["conversation_history"].append({
                        "role": "agent",
                        "content": "No problem! I've cancelled that action. Is there anything else I can help with?",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "approval": {
                            "approval_id": pending.get("approval_id"),
                            "action": pending.get("action"),
                            "params": pending.get("params"),
                            "status": "cancelled",
                        },
                    })
                    return True
                session, rejected = await _mutate_session(session_id, _approve_reject, allow_retry=True, customer_id=customer_id)
                if not rejected:
                    await websocket.send_json({"type": "error", "message": "That request is no longer pending."})
                    continue
                emit_workflow_turn({
                    "session_id": session_id,
                    "customer_id": customer_id,
                    "architecture_mode": settings.agent_architecture_mode,
                    "outcome": "approval_rejected",
                    "approval_id": pending.get("approval_id"),
                    "approval_action": pending.get("action"),
                    "approval_status": "cancelled",
                    "pending_approval": False,
                    "escalated": False,
                })
                await manager.send_personal_message({
                    "type": "agent_response",
                    "message": "No problem! I've cancelled that action. Is there anything else I can help with?",
                    "approval": {
                        "approval_id": pending.get("approval_id"),
                        "action": pending.get("action"),
                        "params": pending.get("params"),
                        "status": "cancelled",
                    },
                    "agent_name": "Adi",
                    "escalated": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)
                continue

            elif pending and decision and decision.decision == "confirm":
                # If resuming from a different domain, restore pending domain as active
                if active_domain and active_domain != pending_domain and pending_domain:
                    def _resume_pending_domain(s):
                        ws = s.get("workflow_state")
                        if isinstance(ws, dict):
                            old_dom = ws.get("active_domain")
                            if old_dom in ("product", "order", "payment"):
                                sus_list = ws.setdefault("suspended_domains", [])
                                if old_dom not in sus_list:
                                    sus_list.append(old_dom)
                                if isinstance(ws.get(f"{old_dom}_state"), dict):
                                    ws[f"{old_dom}_state"]["domain_status"] = "suspended"
                            sus_list = ws.get("suspended_domains", [])
                            if pending_domain in sus_list:
                                sus_list.remove(pending_domain)
                            ws["active_domain"] = pending_domain
                            ws["resumed_domain"] = pending_domain
                            if pending_domain == "order" and isinstance(ws.get("order_state"), dict):
                                ws["order_state"]["domain_status"] = "in_progress"
                            elif pending_domain == "payment" and isinstance(ws.get("payment_state"), dict):
                                ws["payment_state"]["domain_status"] = "in_progress"
                            return True
                        return False

                # Authoritative single trusted claim entrypoint
                claim_outcome: ApprovalClaimOutcome | None = None
                claim_reason: str | None = None

                def _claim_mutator(s):
                    nonlocal claim_outcome, claim_reason
                    if s.get("mode") == "human" or not decision.matches(s.get("pending_approval")):
                        claim_outcome = ApprovalClaimOutcome.ALREADY_CLAIMED
                        return False
                    outcome, reason = claim_pending_approval_in_session(
                        session_data=s,
                        authenticated_customer_id=customer_id,
                        session_id=session_id,
                    )
                    claim_outcome = outcome
                    claim_reason = reason
                    if outcome == ApprovalClaimOutcome.CLAIMED:
                        if active_domain and active_domain != pending_domain:
                            _resume_pending_domain(s)
                        return True
                    return False

                try:
                    session, claimed = await _mutate_session(session_id, _claim_mutator, allow_retry=False, customer_id=customer_id)
                except RuntimeError as e:
                    if "Concurrency conflict" in str(e):
                        claimed = False
                        session = await session_store.get_session(session_id) or {}
                        claim_outcome = ApprovalClaimOutcome.ALREADY_CLAIMED
                    else:
                        raise e

                if not claimed:
                    if claim_outcome == ApprovalClaimOutcome.IDENTITY_MISMATCH:
                        emit_workflow_turn({
                            "session_id": session_id,
                            "customer_id": customer_id,
                            "architecture_mode": settings.agent_architecture_mode,
                            "outcome": "approval_failed",
                            "approval_id": pending.get("approval_id"),
                            "approval_action": pending.get("action"),
                            "approval_status": "failed",
                            "pending_approval": False,
                            "escalated": False,
                        })
                        await manager.send_personal_message({
                            "type": "agent_response",
                            "message": "Approval blocked: Identity mismatch.",
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "failed",
                                "error": "Identity mismatch",
                            },
                            "agent_name": "Adi",
                            "escalated": False,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue

                    if claim_outcome == ApprovalClaimOutcome.SESSION_MISMATCH:
                        emit_workflow_turn({
                            "session_id": session_id,
                            "customer_id": customer_id,
                            "architecture_mode": settings.agent_architecture_mode,
                            "outcome": "approval_failed",
                            "approval_id": pending.get("approval_id"),
                            "approval_action": pending.get("action"),
                            "approval_status": "failed",
                            "pending_approval": False,
                            "escalated": False,
                        })
                        await manager.send_personal_message({
                            "type": "agent_response",
                            "message": "Approval blocked: Session mismatch.",
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "failed",
                                "error": "Session mismatch",
                            },
                            "agent_name": "Adi",
                            "escalated": False,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue

                    if claim_outcome == ApprovalClaimOutcome.SIGNATURE_FAILED:
                        emit_workflow_turn({
                            "session_id": session_id,
                            "customer_id": customer_id,
                            "architecture_mode": settings.agent_architecture_mode,
                            "outcome": "approval_failed",
                            "approval_id": pending.get("approval_id"),
                            "approval_action": pending.get("action"),
                            "approval_status": "failed",
                            "pending_approval": False,
                            "escalated": False,
                        })
                        await manager.send_personal_message({
                            "type": "agent_response",
                            "message": "Approval blocked: Cryptographic signature mismatch or tampering detected.",
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "failed",
                                "error": "Signature mismatch or tampering",
                            },
                            "agent_name": "Adi",
                            "escalated": False,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue

                    if claim_outcome == ApprovalClaimOutcome.EXPIRED:
                        def _cleanup_expired(s):
                            if not decision.matches(s.get("pending_approval")):
                                return False
                            s.pop("pending_approval", None)
                            return True
                        await _mutate_session(session_id, _cleanup_expired, allow_retry=True, customer_id=customer_id)
                        emit_workflow_turn({
                            "session_id": session_id,
                            "customer_id": customer_id,
                            "architecture_mode": settings.agent_architecture_mode,
                            "outcome": "approval_failed",
                            "approval_id": pending.get("approval_id"),
                            "approval_action": pending.get("action"),
                            "approval_status": "expired",
                            "pending_approval": False,
                            "escalated": False,
                        })
                        await manager.send_personal_message({
                            "type": "agent_response",
                            "message": "This approval request has expired. Please submit a new request if you still need assistance.",
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "expired",
                            },
                            "agent_name": "Adi",
                            "escalated": False,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue
                    else:
                        emit_workflow_turn({
                            "session_id": session_id,
                            "customer_id": customer_id,
                            "architecture_mode": settings.agent_architecture_mode,
                            "outcome": "approval_failed",
                            "approval_id": pending.get("approval_id"),
                            "approval_action": pending.get("action"),
                            "approval_status": "already_claimed",
                            "pending_approval": False,
                            "escalated": False,
                        })
                        await manager.send_personal_message({
                            "type": "agent_response",
                            "message": "This action is already being processed or has already been completed.",
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "already_claimed",
                            },
                            "agent_name": "Adi",
                            "escalated": False,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue

                # 4. Successfully claimed! Execute within trusted boundary
                emit_workflow_turn({
                    "session_id": session_id,
                    "customer_id": customer_id,
                    "architecture_mode": settings.agent_architecture_mode,
                    "outcome": "approval_executing",
                    "approval_id": pending.get("approval_id"),
                    "approval_action": pending.get("action"),
                    "approval_status": "executing",
                    "pending_approval": True,
                    "escalated": False,
                })
                await manager.send_personal_message({
                    "type": "agent_response",
                    "message": f"Checking your request for order #{decision.order_id}...",
                    "approval": {
                        "approval_id": pending.get("approval_id"),
                        "action": pending.get("action"),
                        "params": pending.get("params"),
                        "status": "executing",
                    },
                    "agent_name": "Adi",
                    "escalated": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)

                claimed_approval = session.get("pending_approval") or pending
                reserved = False
                try:
                    await asyncio.to_thread(approval_recovery.reserve, claimed_approval)
                    reserved = True
                except Exception:
                    logger.exception("Cannot persist approval before execution")
                    exec_result = ApprovalExecutionResult(
                        success=False, action=pending_action, operation_key=pending["operation_key"],
                        status=ApprovalStatus.FAILED, error="Recovery storage unavailable",
                        response_text="I could not safely submit this request. Please try again later.",
                    )
                else:
                    exec_result = await execute_approved_action(
                        approval=claimed_approval,
                        authenticated_customer_id=customer_id,
                        session_id=session_id,
                        **({"cancellation": decision.cancellation()} if pending_action == "cancel_order" else {}),
                    )

                async def finish_recovery():
                    if reserved:
                        try:
                            await asyncio.to_thread(approval_recovery.finish, pending["operation_key"], exec_result.is_uncertain)
                        except Exception:
                            logger.exception("Approval recovery record retained for verification")

                output_guard = validate_output(exec_result.response_text)
                final_response_text = output_guard.sanitized_text

                if exec_result.success:
                    def _finalize_success(s):
                        p = s.get("pending_approval")
                        if not decision.matches(p) or p.get("operation_key") != pending.get("operation_key"):
                            return False
                        s.pop("pending_approval", None)
                        s["conversation_history"].append({
                            "role": "agent",
                            "content": final_response_text,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "succeeded",
                                "operation_key": pending.get("operation_key"),
                                "authoritative": True,
                            },
                        })
                        ws = s.get("workflow_state")
                        if isinstance(ws, dict):
                            if pending_domain == "order" and isinstance(ws.get("order_state"), dict):
                                ws["order_state"]["domain_status"] = "completed"
                            elif pending_domain == "payment" and isinstance(ws.get("payment_state"), dict):
                                ws["payment_state"]["domain_status"] = "completed"
                        return True
                    await _mutate_session(session_id, _finalize_success, allow_retry=True, customer_id=customer_id)
                    await finish_recovery()
                    emit_workflow_turn({
                        "session_id": session_id,
                        "customer_id": customer_id,
                        "architecture_mode": settings.agent_architecture_mode,
                        "outcome": "approval_succeeded",
                        "approval_id": pending.get("approval_id"),
                        "approval_action": pending.get("action"),
                        "approval_status": "succeeded",
                        "pending_approval": False,
                        "escalated": False,
                    })
                    await manager.send_personal_message({
                        "type": "agent_response",
                        "message": final_response_text,
                        "approval": {
                            "approval_id": pending.get("approval_id"),
                            "action": pending.get("action"),
                            "params": pending.get("params"),
                            "status": "succeeded",
                            "operation_key": pending.get("operation_key"),
                            "authoritative": True,
                        },
                        "agent_name": "Adi",
                        "escalated": False,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }, session_id)
                else:
                    def _finalize_failure(s):
                        p = s.get("pending_approval")
                        if not decision.matches(p) or p.get("operation_key") != pending.get("operation_key"):
                            return False
                        s.pop("pending_approval", None)
                        s["conversation_history"].append({
                            "role": "agent",
                            "content": final_response_text,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "approval": {
                                "approval_id": pending.get("approval_id"),
                                "action": pending.get("action"),
                                "params": pending.get("params"),
                                "status": "uncertain" if exec_result.is_uncertain else "failed",
                                "operation_key": pending.get("operation_key"),
                                "error": exec_result.error,
                                "authoritative": not exec_result.is_uncertain,
                            },
                        })
                        return True
                    await _mutate_session(session_id, _finalize_failure, allow_retry=True, customer_id=customer_id)
                    await finish_recovery()
                    outcome_name = "approval_uncertain" if exec_result.is_uncertain else "approval_failed"
                    emit_workflow_turn({
                        "session_id": session_id,
                        "customer_id": customer_id,
                        "architecture_mode": settings.agent_architecture_mode,
                        "outcome": outcome_name,
                        "approval_id": pending.get("approval_id"),
                        "approval_action": pending.get("action"),
                        "approval_status": "uncertain" if exec_result.is_uncertain else "failed",
                        "pending_approval": False,
                        "escalated": False,
                    })
                    await manager.send_personal_message({
                        "type": "agent_response",
                        "message": final_response_text,
                        "approval": {
                            "approval_id": pending.get("approval_id"),
                            "action": pending.get("action"),
                            "params": pending.get("params"),
                            "status": "uncertain" if exec_result.is_uncertain else "failed",
                            "operation_key": pending.get("operation_key"),
                            "error": exec_result.error,
                            "authoritative": not exec_result.is_uncertain,
                        },
                        "agent_name": "Adi",
                        "escalated": False,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }, session_id)
                continue



            # Send typing indicator (only when AI will actually process)
            await manager.send_personal_message({
                "type": "typing",
                "agent_name": "Adi",
            }, session_id)

            # Run LangGraph
            try:
                initial_state: AgentState = {
                    "customer_id": customer_id,
                    "customer_name": session.get("customer_name"),
                    "session_id": session_id,
                    "client_request_id": client_request_id,
                    "message": message,
                    "conversation_history": session["conversation_history"],
                    "intent": "",
                    "sentiment": "",
                    "urgency": "",
                    "route_to": "",
                    "tool_results": None,
                    "response": None,
                    "escalated": False,
                    "pending_approval": session.get("pending_approval"),
                    "approval_granted": None,
                    "workflow_state": session.get("workflow_state", {
                        "session_id": session_id,
                        "customer_id": customer_id,
                        "turn_count": 0
                    }),
                }

                # Invoke LangGraph with timeout and periodic typing keepalive
                timeout_secs = settings.langgraph_timeout
                async def _keepalive_typing():
                    try:
                        while True:
                            await asyncio.sleep(4)
                            await manager.send_personal_message({
                                "type": "typing",
                                "agent_name": "Adi",
                            }, session_id)
                    except asyncio.CancelledError:
                        pass

                turn_started = time.perf_counter()
                typing_task = asyncio.create_task(_keepalive_typing())
                try:
                    active_graph = (
                        domain_support_graph
                        if settings.agent_architecture_mode.startswith("v2_")
                        else customer_support_graph
                    )
                    if pending_handoff:
                        ticket_id = pending_handoff["ticket_id"]
                        result = {
                            **pending_handoff["payload"],
                            "response": f"Ticket #{ticket_id} was created. I’m connecting you with a human agent.",
                            "escalated": True,
                            "guardian_action": "create_ticket",
                            "guardian_ticket_id": ticket_id,
                            "guardian_reason": pending_handoff["escalation_reason"],
                        }
                    else:
                        with chat_tracing():
                            result = await asyncio.wait_for(
                                active_graph.ainvoke(initial_state),
                                timeout=timeout_secs,
                            )
                except asyncio.TimeoutError:
                    logger.error(f"LangGraph timed out after {timeout_secs}s for session {session_id}")
                    emit_workflow_turn({
                        "session_id": session_id,
                        "customer_id": customer_id,
                        "architecture_mode": settings.agent_architecture_mode,
                        "escalated": False,
                        "latency_ms": round((time.perf_counter() - turn_started) * 1000, 1),
                        "outcome": "timeout",
                    })
                    await manager.send_personal_message({
                        "type": "agent_response",
                        "message": "I'm taking longer than expected to process your request. Please try again or ask for a human agent.",
                        "agent_name": "Adi",
                        "escalated": False,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }, session_id)
                    continue
                finally:
                    typing_task.cancel()

                # We still re-check mode but the whole mutation must be atomic
                raw_response = result.get("response", "I'm sorry, I couldn't process your request.")
                handoff_requested = bool(result.get("escalated"))
                is_escalated = False
                if handoff_requested:
                    handoff_id = uuid.UUID(pending_handoff["handoff_request_id"]) if pending_handoff else None
                    is_escalated, handoff_failure = await _confirm_graph_handoff(
                        result, session_id, customer_id, client_request_id, message, handoff_id=handoff_id,
                    )
                    if is_escalated and request_uuid and result.get("guardian_action") == "create_ticket":
                        try:
                            await asyncio.to_thread(complete_pending_handoff, customer_id, request_uuid)
                        except Exception:
                            logger.exception("Pending handoff acknowledgement failed for session %s", session_id)
                    if handoff_failure:
                        raw_response = handoff_failure
                        workflow = result.get("workflow_state")
                        if workflow and workflow.get("global_status") == "escalated":
                            previous_status = (session.get("workflow_state") or {}).get("global_status")
                            result["workflow_state"] = {**workflow, "global_status": previous_status or "in_progress"}

                emit_workflow_turn({
                    "session_id": session_id,
                    "customer_id": customer_id,
                    "architecture_mode": settings.agent_architecture_mode,
                    "domain": result.get("semantic_domain"),
                    "intent": result.get("intent"),
                    "semantic_confidence": result.get("semantic_confidence"),
                    "raw_classifier_intent": result.get("raw_classifier_intent"),
                    "is_continuation": result.get("is_continuation"),
                    "entity_keys": result.get("entity_keys"),
                    "semantic_failure_type": result.get("semantic_failure_type"),
                    "pre_turn_workflow_domain": result.get("pre_turn_workflow_domain"),
                    "supervisor_action": result.get("supervisor_action"),
                    "supervisor_reason": result.get("supervisor_reason"),
                    "guardian_action": result.get("guardian_action"),
                    "guardian_reason": result.get("guardian_reason"),
                    "ticket_id": result.get("guardian_ticket_id"),
                    "guardian_ticket_id": result.get("guardian_ticket_id"),
                    "pending_approval": bool(result.get("pending_approval")),
                    "approval_id": (result.get("pending_approval") or {}).get("approval_id"),
                    "approval_action": (result.get("pending_approval") or {}).get("action"),
                    "approval_status": "pending" if result.get("pending_approval") else None,
                    "escalated": is_escalated,
                    "latency_ms": round((time.perf_counter() - turn_started) * 1000, 1),
                    "outcome": (
                        "handoff_unconfirmed" if handoff_requested and not is_escalated
                        else "approval_proposed" if result.get("pending_approval") else "response_generated"
                    ),
                })

                # ── Output Guardrails ──
                if not is_escalated:
                    raw_response = remove_unconfirmed_handoff_claims(raw_response)
                output_guard = validate_output(raw_response)
                response_text = output_guard.sanitized_text
                if output_guard.violations:
                    logger.warning(
                        f"Output guardrails triggered for session {session_id}",
                        extra={"violations": output_guard.violations, "risk_score": output_guard.risk_score},
                    )

                p = result.get("pending_approval")
                old_p_id = (session.get("pending_approval") or {}).get("approval_id")
                is_new_proposal = bool(p and (not old_p_id or p.get("approval_id") != old_p_id))
                turn_intent = str(result.get("intent", "")).lower()
                is_proposal_turn = bool(
                    p and (
                        is_new_proposal
                        or (p.get("action") == "cancel_order" and turn_intent in {"cancel_order", "order_cancellation", "cancellation"})
                        or (p.get("action") == "process_refund" and turn_intent in {"refund", "refund_request", "process_refund"})
                    )
                )

                reply_id = str(uuid.uuid4())

                def _apply_graph_result(s):
                    if s.get("mode") == "human" and not is_escalated:
                        return False
                    if is_escalated:
                        s["mode"] = "human"
                    
                    if p:
                        current = s.get("pending_approval") or {}
                        if current.get("approval_id") != old_p_id or current.get("status", "pending") != "pending":
                            return False
                        s["pending_approval"] = p
                        if is_new_proposal:
                            s["pending_approval"]["original_message"] = message
                            s["pending_approval"]["intent"] = result.get("intent", "")

                    if result.get("workflow_state"):
                        s["workflow_state"] = result["workflow_state"]

                    s["workflow_outcome"] = {
                        "domain": result.get("semantic_domain"),
                        "guardian_action": result.get("guardian_action"),
                        "guardian_reason": result.get("guardian_reason"),
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }

                    agent_entry = {
                        "message_id": reply_id,
                        "role": "agent",
                        "content": response_text,
                        "escalated": is_escalated,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    if p and is_proposal_turn:
                        agent_entry["approval"] = {
                            "approval_id": p.get("approval_id"),
                            "action": p.get("action"),
                            "params": p.get("params"),
                            "status": "pending",
                            "message": p.get("message"),
                        }
                    s["conversation_history"].append(agent_entry)
                    return True

                try:
                    # NEVER blindly merge arbitrary typed domain state. 
                    session, was_changed = await _mutate_session(session_id, _apply_graph_result, allow_retry=is_escalated, customer_id=customer_id)
                    if not was_changed:
                        logger.info(f"AI response discarded for {session_id} - agent took over during processing.")
                        continue
                except RuntimeError as e:
                    if "Concurrency conflict" in str(e):
                        logger.error(f"CAS conflict on graph result for session {session_id}: {e}")
                        await manager.send_personal_message({
                            "type": "error",
                            "message": "The conversation was updated in another window. Please try your request again.",
                            "agent_name": "Adi",
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }, session_id)
                        continue
                    raise e

                # Send response to customer
                response_payload = {
                    "message_id": reply_id,
                    "type": "agent_response",
                    "session_id": session_id,
                    "message": response_text,
                    "intent": result.get("intent", ""),
                    "sentiment": result.get("sentiment", ""),
                    "urgency": result.get("urgency", ""),
                    "domain": result.get("semantic_domain", ""),
                    "guardian_action": result.get("guardian_action", ""),
                    "guardian_reason": result.get("guardian_reason", ""),
                    "escalated": is_escalated,
                    "agent_name": "Adi",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
                if p and is_proposal_turn:
                    response_payload["approval"] = {
                        "approval_id": p.get("approval_id"),
                        "action": p.get("action"),
                        "params": p.get("params"),
                        "status": "pending",
                        "message": p.get("message"),
                    }
                await manager.send_personal_message(response_payload, session_id)

                # Broadcast to monitoring agents
                await manager.broadcast_to_agents({
                    "type": "agent_response",
                    **response_payload,
                }, session_id)

                if is_escalated:
                    await manager.broadcast_to_all_agents({
                        "type": "escalation_alert",
                        "session_id": session_id,
                        "customer_id": customer_id,
                        "sentiment": result.get("sentiment", "negative"),
                        "urgency": result.get("urgency", "high"),
                        "last_message": message,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    })

            except Exception as e:
                logger.error(f"LangGraph error for session {session_id}: {e}")
                emit_workflow_turn({
                    "session_id": session_id,
                    "customer_id": customer_id,
                    "architecture_mode": settings.agent_architecture_mode,
                    "escalated": False,
                    "latency_ms": round((time.perf_counter() - turn_started) * 1000, 1) if "turn_started" in locals() else 0.0,
                    "outcome": "error",
                })
                await manager.send_personal_message({
                    "type": "error",
                    "message": "I'm experiencing a technical issue. Please try again or ask for a human agent.",
                    "agent_name": "Adi",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }, session_id)

    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.error(f"Error in customer websocket: {e}")
        
    finally:
        manager.disconnect_customer(session_id, websocket)
        logger.info(f"Customer disconnected: {session_id}")
        
        if session_id not in manager.active_connections and transcript_writer.running:
            try:
                latest = await session_store.get_session(session_id)
                if latest and latest.get("customer_id") == authenticated_customer_id:
                    session = latest
            except Exception:
                logger.exception("Could not read the latest transcript for session %s", session_id)
            finally:
                if session_id not in manager.active_connections:
                    transcript_writer.submit(session_id, session, disconnected=True)


async def handle_agent_ws(websocket: WebSocket, session_id: str):
    """
    Handler for agent dashboard WebSocket connections.
    Allows agents to monitor and take over customer conversations.
    """
    await manager.connect_agent(websocket, session_id)

    try:
        # Send current conversation history to the agent
        session = await _get_session(session_id)
        cust_id = session.get("customer_id")
        if cust_id:
            try:
                from app.persistence.escalation import ensure_durable_escalation_state
                from app.models import EscalationLifecycleStatus
                d_status = await asyncio.to_thread(ensure_durable_escalation_state, session_id, cust_id)
                if d_status == EscalationLifecycleStatus.ACTIVE and session.get("mode") != "human":
                    def _set_mode(s):
                        s["mode"] = "human"
                        return True
                    session, _ = await _mutate_session(session_id, _set_mode, allow_retry=True)
            except Exception as e:
                logger.debug(f"Could not sync initial agent ws durable state: {e}")

        await websocket.send_text(json.dumps({
            "type": "session_state",
            "session_id": session_id,
            "conversation_history": session.get("conversation_history", []),
            "customer_id": session.get("customer_id"),
            "mode": session.get("mode", "ai"),
        }))

        while True:
            try:
                raw = await websocket.receive_text()
            except RuntimeError as e:
                logger.warning(f"WebSocket RuntimeError (agent likely disconnected): {e}")
                break
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = data.get("type", "")

            if msg_type == "agent_message":
                session = await _get_session(session_id)
                # Keep AI and human modes mutually exclusive.
                if session.get("mode") != "human":
                    customer_id = session.get("customer_id")
                    if customer_id:
                        try:
                            from app.persistence.escalation import ensure_durable_escalation_state
                            from app.models import EscalationLifecycleStatus
                            d_status = await asyncio.to_thread(ensure_durable_escalation_state, session_id, customer_id)
                            if d_status == EscalationLifecycleStatus.ACTIVE:
                                def _sync_human(s):
                                    s["mode"] = "human"
                                    return True
                                session, _ = await _mutate_session(session_id, _sync_human, allow_retry=True)
                        except Exception:
                            pass

                if session.get("mode") != "human":
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Take over the conversation before sending a human-agent reply.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))
                    continue

                # Human agent is sending a message to the customer
                agent_message = data.get("message", "").strip()
                agent_name = data.get("agent_name", "Support Agent")

                if not agent_message:
                    continue

                raw_message_id = data.get("client_message_id")
                try:
                    message_id = str(uuid.uuid4() if raw_message_id is None else uuid.UUID(raw_message_id))
                except (ValueError, TypeError, AttributeError):
                    await websocket.send_text(json.dumps({
                        "type": "error", "message": "Invalid message ID. Please try again.",
                    }))
                    continue

                timestamp = datetime.now(timezone.utc).isoformat()
                entry = {
                    "role": "agent",
                    "content": agent_message,
                    "timestamp": timestamp,
                    "human_agent": True,
                    "agent_name": agent_name,
                    "message_id": message_id,
                }

                def _agent_message(s):
                    history = s["conversation_history"]
                    if s.get("mode") != "human" or any(
                        item.get("human_agent") and item.get("message_id") == message_id for item in history
                    ):
                        return False
                    history.append(entry)
                    return True

                session, saved = await _mutate_session(session_id, _agent_message, allow_retry=True)
                if not saved:
                    if session.get("mode") != "human":
                        await websocket.send_text(json.dumps({
                            "type": "error",
                            "message": "Take over the conversation before sending a human-agent reply.",
                        }))
                    continue

                out_msg = {
                    "type": "human_message",
                    "session_id": session_id,
                    "message": agent_message,
                    "agent_name": agent_name,
                    "timestamp": timestamp,
                    "message_id": message_id,
                }
                await manager.send_personal_message(out_msg, session_id)
                await manager.broadcast_to_agents(out_msg, session_id)

            elif msg_type == "takeover":
                # Persist the takeover before changing Redis/in-memory session mode.
                client_request_id_str = data.get("client_request_id")
                session = await _get_session(session_id)
                customer_id = session.get("customer_id")

                if not customer_id:
                    try:
                        from app.tools import supabase
                        row = await asyncio.to_thread(
                            supabase.table("session_escalation_state")
                            .select("customer_id").eq("session_id", session_id).execute
                        )
                        if row.data and row.data[0].get("customer_id"):
                            customer_id = row.data[0]["customer_id"]
                            def _set_cust(s):
                                s["customer_id"] = customer_id
                                return True
                            session, _ = await _mutate_session(session_id, _set_cust, allow_retry=True)
                    except Exception as e:
                        logger.debug(f"Failed to fetch customer_id from table: {e}")

                if not client_request_id_str or not customer_id:
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Takeover requires a valid request ID and customer session.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))
                    continue

                try:
                    from app.persistence.escalation import ensure_durable_escalation_state
                    from app.models import EscalationLifecycleStatus
                    durable_status = await asyncio.to_thread(
                        ensure_durable_escalation_state, session_id, customer_id
                    )

                    if durable_status != EscalationLifecycleStatus.ACTIVE:
                        from app.escalation.service import (
                            EscalationService, EscalationRequest, IdempotencyConflict
                        )
                        latest_customer_message = next(
                            (
                                item.get("content", "")
                                for item in reversed(session.get("conversation_history", []))
                                if item.get("role") == "customer"
                            ),
                            "",
                        )
                        request = EscalationRequest(
                            customer_id=customer_id,
                            session_id=session_id,
                            client_request_id=uuid.UUID(client_request_id_str),
                            sentiment="neutral",
                            urgency="normal",
                            last_message=latest_customer_message,
                            customer_notification_required=False,
                        )
                        result = await asyncio.to_thread(
                            EscalationService.escalate_session, request
                        )
                        try:
                            from app.email_service import send_escalation_email
                            await asyncio.to_thread(
                                send_escalation_email,
                                customer_email=None,
                                customer_name=None,
                                session_id=session_id,
                                reason="Human agent takeover",
                                sentiment="neutral",
                                urgency="normal"
                            )
                        except Exception as mail_err:
                            logger.debug(f"Escalation email dispatch skipped: {mail_err}")
                        if not (result.is_success or result.status == "bypassed"):
                            await websocket.send_text(json.dumps({
                                "type": "error",
                                "message": result.error or result.message or "Could not persist takeover.",
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            }))
                            continue

                    def _takeover(s):
                        s["mode"] = "human"
                        return True
                    session, _ = await _mutate_session(
                        session_id, _takeover, allow_retry=True
                    )
                    mode_msg = {
                        "type": "mode_change",
                        "mode": "human",
                        "agent_name": data.get("agent_name", "Support Agent"),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    await manager.send_personal_message(mode_msg, session_id)
                    await manager.broadcast_to_agents(mode_msg, session_id)
                except Exception as e:
                    logger.error(f"Failed to persist takeover for session {session_id}: {e}")
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Could not take over this conversation. Please retry.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))

            elif msg_type == "release":
                # Agent is returning the conversation to the AI
                client_request_id_str = data.get("client_request_id")
                if not client_request_id_str:
                    logger.error("Missing client_request_id for release.")
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Missing client_request_id for release.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))
                    continue
                
                session = await _get_session(session_id)
                customer_id = session.get("customer_id")
                if not customer_id:
                    try:
                        from app.tools import supabase
                        row = await asyncio.to_thread(
                            supabase.table("session_escalation_state")
                            .select("customer_id").eq("session_id", session_id).execute
                        )
                        if row.data and row.data[0].get("customer_id"):
                            customer_id = row.data[0]["customer_id"]
                    except Exception:
                        pass

                if not customer_id:
                    logger.error("No customer_id associated with session.")
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "No customer_id associated with session.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))
                    continue
                    
                from app.escalation.service import EscalationService, ReleaseRequest, IdempotencyConflict
                
                try:
                    req = ReleaseRequest(
                        customer_id=customer_id,
                        session_id=session_id,
                        client_request_id=uuid.UUID(client_request_id_str)
                    )
                    res = await asyncio.to_thread(EscalationService.release_session, req)
                    
                    if res.status == "success":
                        def _release(s):
                            s["mode"] = "ai"
                            return True
                        session, _ = await _mutate_session(session_id, _release, allow_retry=True)
                        mode_msg = {
                            "type": "mode_change",
                            "mode": "ai",
                            "agent_name": data.get("agent_name", "AI Assistant"),
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }
                        await manager.send_personal_message(mode_msg, session_id)
                        await manager.broadcast_to_agents(mode_msg, session_id)
                    else:
                        logger.error(f"Release failed: {res.error}")
                        await websocket.send_text(json.dumps({
                            "type": "error",
                            "message": res.error or res.message or "Release failed.",
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        }))
                        
                except IdempotencyConflict as ic:
                    logger.warning(f"Idempotency conflict on release: {ic}")
                    def _release_conflict(s):
                        s["mode"] = "ai"
                        return True
                    await _mutate_session(session_id, _release_conflict, allow_retry=True)
                    mode_msg = {
                        "type": "mode_change",
                        "mode": "ai",
                        "agent_name": data.get("agent_name", "AI Assistant"),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                    await manager.send_personal_message(mode_msg, session_id)
                    await manager.broadcast_to_agents(mode_msg, session_id)
                except Exception as e:
                    logger.error(f"Exception during release: {e}")
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": "Exception during release. Please retry.",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }))

    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect_agent(websocket, session_id)
        logger.info(f"Agent disconnected from session: {session_id}")
