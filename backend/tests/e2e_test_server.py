"""
Isolated FastAPI Test Server for Playwright Browser E2E Tests.

Features:
- Runs real FastAPI application (app.main:app) on port 8002.
- Mocked mutation adapters for process_refund and cancel_order (zero live DB/gateway changes).
- Mocked customer lookup and dev-login.
- Deterministic LangGraph domain responses for all test scenarios.
- Controlled simulation endpoints (/api/test/e2e/simulate, /api/test/e2e/state, /api/test/e2e/reset).
- In-memory session store (zero external Redis dependency).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

import jwt
import uvicorn
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from postgrest import SyncPostgrestClient

# Ensure backend root is on sys.path
backend_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_root))

from app.config import settings
from scripts.rebuild_demo import _connect_validated_target, validate_demo_database_url

# Force test configuration
import tempfile
from types import SimpleNamespace
from app import approval_recovery
_recovery_tmp = tempfile.TemporaryDirectory()
approval_recovery.settings = SimpleNamespace(transcript_spool_path=Path(_recovery_tmp.name) / "test.json")
settings.debug_mode = True
settings.jwt_secret = "dev-secret-key-that-is-long-enough-for-testing-purposes"
settings.approval_signing_secret = "test-approval-signing-secret-key-for-hmac-32chars"
settings.agent_architecture_mode = "v2_all"
settings.outbox_worker_mode = "disabled"
settings.outbox_worker_enabled = False
settings.reconciliation_enabled = False
settings.support_team_email = "support@example.test"

# Ensure in-memory session storage
import app.persistence.session as session_module
session_module.redis_client = None
session_store = session_module.session_store
session_store.clear()
import app.main as main_module
from contextlib import asynccontextmanager

@asynccontextmanager
async def offline_transcript_persistence():
    yield

main_module._run_startup_checks = lambda: None
main_module.transcript_persistence = offline_transcript_persistence
from app.main import app
from app.models import ApprovalStatus
from app.agents.approval_service import (
    ApprovalClaimOutcome,
    ApprovalExecutionResult,
    create_pending_approval,
    execute_approved_action as original_execute_approved_action,
)

logger = logging.getLogger("e2e.test_server")

# ──────────────────────────────────────────────
# State Tracking & Deterministic Mutation Mocks
# ──────────────────────────────────────────────

state_tracker = {
    "refund_calls": [],
    "cancellation_calls": [],
    "email_calls": [],
    "simulated_outcome": None,
}


def mock_process_refund(order_id: int, customer_id: Optional[int] = None, client_request_id: Optional[str] = None, amount: Optional[float] = None, reason: Optional[str] = None, **kwargs):
    logger.info(f"[TEST MOCK] process_refund called for order {order_id}, customer {customer_id}")
    state_tracker["refund_calls"].append({
        "order_id": order_id,
        "customer_id": customer_id,
        "amount": amount,
        "reason": reason,
        "client_request_id": client_request_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    return json.dumps({
        "status": "success",
        "order_id": order_id,
        "refund_id": f"ref_{order_id}_{uuid.uuid4().hex[:6]}",
        "message": f"Refund of ${amount or 150.0} for order #{order_id} processed successfully.",
    })


def mock_cancel_order(order_id: int, customer_id: Optional[int] = None, client_request_id: Optional[str] = None, reason: Optional[str] = None, **kwargs):
    logger.info(f"[TEST MOCK] cancel_order called for order {order_id}, customer {customer_id}")
    state_tracker["cancellation_calls"].append({
        "explanation": kwargs.get("explanation"),
        "order_id": order_id,
        "customer_id": customer_id,
        "reason": reason,
        "client_request_id": client_request_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    return json.dumps({
        "status": "success",
        "order_id": order_id,
        "message": f"Order #{order_id} has been cancelled successfully.",
    })


def mock_send_escalation_email(*args, **kwargs):
    state_tracker["email_calls"].append({"args": args, "kwargs": kwargs})
    return True


def mock_lookup_customer(query: str):
    return json.dumps([{
        "id": 1,
        "name": "Amit Sharma",
        "email": "amit.sharma@example.com",
        "phone": "+91 98765 43210",
        "status": "active",
    }])


# Patch tools in app
import app.tools as tools_module
import app.routes as routes_module
import app.email_service as email_module
import app.websocket.chat_handler as chat_handler_module
import app.persistence.escalation as escalation_module
import app.escalation.service as escalation_service_module
from app.models import EscalationLifecycleStatus
from app.websocket import rate_limiter

original_ensure_escalation_state = escalation_module.ensure_durable_escalation_state


def e2e_ensure_durable_escalation_state(session_id, customer_id):
    if demo_gateway is not None and customer_id in (3, 8):
        return original_ensure_escalation_state(session_id, customer_id)
    return EscalationLifecycleStatus.NONE


demo_gateway = None
demo_port = os.getenv("TEST_DEMO_POSTGREST_PORT")
if demo_port:
    demo_secret = os.getenv("TEST_DEMO_GATEWAY_SECRET")
    if not demo_secret:
        raise RuntimeError("TEST_DEMO_GATEWAY_SECRET is required when TEST_DEMO_POSTGREST_PORT is set.")
    demo_gateway_token = jwt.encode(
        {"role": "service_role", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        demo_secret, algorithm="HS256",
    )
    demo_gateway = SyncPostgrestClient(
        f"http://127.0.0.1:{int(demo_port)}",
        headers={"Authorization": "Bearer " + demo_gateway_token},
    )
    escalation_module.supabase = demo_gateway
    escalation_service_module.supabase = demo_gateway


class MockQuery:
    def __init__(self, name):
        self.name = name
        self.columns = "*"
        self.filters = {}

    def select(self, columns="*", **kwargs):
        self.columns = columns
        return self

    def eq(self, field, value):
        self.filters[field] = value
        return self

    def limit(self, *args, **kwargs): return self
    def order(self, *args, **kwargs): return self
    def execute(self):
        if demo_gateway is not None and self.name == "customers" and (
            self.filters.get("email", "").endswith("@example.test") or self.filters.get("id", 1) != 1
        ):
            query = demo_gateway.table(self.name).select(self.columns)
            for field, value in self.filters.items():
                query = query.eq(field, value)
            return query.execute()
        class Resp:
            data = [{"id": 1, "name": "Amit Sharma", "email": "amit.sharma@example.com", "customer_id": 1, "status": "delivered"}]
        return Resp()

class MockSupabase:
    def table(self, name):
        if demo_gateway is not None and name in {"conversations", "tickets", "orders"}:
            return demo_gateway.table(name)
        return MockQuery(name)

    def rpc(self, name, params=None):
        if name in {"order_triage", "load_claim_assessment"}:
            if demo_gateway is None:
                raise RuntimeError("The order triage integration requires a seeded local PostgREST gateway.")
            return demo_gateway.rpc(name, params)
        class Rpc:
            def execute(self):
                class Resp:
                    data = {"status": "success"}
                return Resp()
        return Rpc()

mock_supabase_client = MockSupabase()
tools_module.supabase = mock_supabase_client
routes_module.supabase = mock_supabase_client

async def mock_dev_login(email: str):
    expiration = datetime.now(timezone.utc) + timedelta(minutes=60)
    payload = {
        "sub": "1",
        "role": "customer",
        "exp": expiration,
        "email": email,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return {"access_token": token, "token_type": "bearer"}

routes_module.dev_login = mock_dev_login
escalation_module.ensure_durable_escalation_state = e2e_ensure_durable_escalation_state
tools_module.process_refund = mock_process_refund
tools_module.cancel_order = mock_cancel_order
tools_module.lookup_customer = mock_lookup_customer
routes_module.lookup_customer = mock_lookup_customer
email_module.send_escalation_email = mock_send_escalation_email


# ──────────────────────────────────────────────
# Controlled execute_approved_action wrapper
# ──────────────────────────────────────────────

async def intercepted_execute_approved_action(*args, **kwargs):
    sim = state_tracker.get("simulated_outcome")
    approval = kwargs.get("approval") or (args[0] if args else {})
    if isinstance(approval, dict):
        action = approval.get("action", "process_refund")
        op_key = str(approval.get("operation_key", "00000000-0000-0000-0000-000000000000"))
        order_id = approval.get("params", {}).get("order_id", 4004)
    else:
        action = getattr(approval, "action", "process_refund")
        op_key = str(getattr(approval, "operation_key", "00000000-0000-0000-0000-000000000000"))
        order_id = getattr(approval, "params", {}).get("order_id", 4004)

    if sim == "failed":
        logger.info("[TEST SIMULATION] Returning simulated FAILED outcome")
        return ApprovalExecutionResult(
            success=False,
            action=action,
            operation_key=op_key,
            response_text=f"Refund Request Failed for Order #{order_id}: Insufficient merchant ledger balance.",
            error="Insufficient merchant ledger balance.",
            status=ApprovalStatus.FAILED,
            is_uncertain=False,
        )
    elif sim == "uncertain":
        logger.info("[TEST SIMULATION] Returning simulated UNCERTAIN outcome")
        return ApprovalExecutionResult(
            success=False,
            action=action,
            operation_key=op_key,
            response_text=f"Outcome Uncertain — Verification Active for Order #{order_id}. Idempotent background reconciliation is active.",
            error="Gateway timeout contacting acquiring bank. Background reconciliation active.",
            status=ApprovalStatus.FAILED,
            is_uncertain=True,
        )
    elif sim == "expired":
        logger.info("[TEST SIMULATION] Returning simulated EXPIRED outcome")
        return ApprovalExecutionResult(
            success=False,
            action=action,
            operation_key=op_key,
            response_text=f"Approval request expired for Order #{order_id}.",
            error="Approval request expired. Please ask again if still required.",
            status=ApprovalStatus.EXPIRED,
            is_uncertain=False,
        )
    elif sim == "tampered":
        logger.info("[TEST SIMULATION] Returning simulated TAMPERED outcome")
        return ApprovalExecutionResult(
            success=False,
            action=action,
            operation_key=op_key,
            response_text="Approval blocked: Cryptographic signature mismatch or tampering detected.",
            error="Cryptographic signature verification failed: Payload was tampered.",
            status=ApprovalStatus.FAILED,
            is_uncertain=False,
        )
    elif sim == "already_claimed":
        logger.info("[TEST SIMULATION] Returning simulated ALREADY_CLAIMED outcome")
        return ApprovalExecutionResult(
            success=False,
            action=action,
            operation_key=op_key,
            response_text="This action is already being processed or has already been completed.",
            error="Action already claimed or completed.",
            status=ApprovalStatus.FAILED,
            is_uncertain=False,
        )

    # Standard execution path
    return await original_execute_approved_action(*args, **kwargs)

chat_handler_module.execute_approved_action = intercepted_execute_approved_action


# ──────────────────────────────────────────────
# Deterministic Domain Support Graph Mock
# ──────────────────────────────────────────────

async def mock_graph_ainvoke(inputs: dict, *args, **kwargs) -> dict:
    last_msg = inputs.get("message", "")
    if not last_msg and inputs.get("messages"):
        m = inputs["messages"][-1]
        last_msg = getattr(m, "content", str(m))
    session_id = inputs.get("session_id", "test-session")
    customer_id = inputs.get("customer_id", 1) or 1
    clean = last_msg.lower().strip()

    logger.info(f"[TEST GRAPH] Processing customer turn: '{last_msg}'")

    if "refund" in clean and ("4004" in clean or "order" in clean):
        proposal = create_pending_approval(
            action="process_refund",
            params={"order_id": 4004},
            customer_id=customer_id,
            session_id=session_id,
            message="Would you like me to process a refund for order #4004?",
        )
        return {
            "response": "I can help refund order #4004. Would you like me to process this refund?",
            "pending_approval": proposal.model_dump(),
            "workflow_state": {
                "active_domain": "payment",
                "state_revision": 1,
                "session_id": session_id,
                "customer_id": customer_id,
                "turn_count": 1,
                "payment_state": {"domain_status": "in_progress", "order_id": 4004},
            },
            "semantic_domain": "payment",
            "intent": "process_refund",
            "escalated": False,
        }

    elif "cancel" in clean and ("1001" in clean or "order" in clean) and "do not cancel" not in clean and "don't cancel" not in clean:
        proposal = create_pending_approval(
            action="cancel_order",
            params={"order_id": 1001},
            customer_id=customer_id,
            session_id=session_id,
            message="Would you like me to cancel order #1001?",
        )
        return {
            "response": "I can cancel order #1001 for you. Please review and confirm below.",
            "pending_approval": proposal.model_dump(),
            "workflow_state": {
                "active_domain": "order",
                "state_revision": 1,
                "session_id": session_id,
                "customer_id": customer_id,
                "turn_count": 1,
                "order_state": {"domain_status": "in_progress", "order_id": 1001},
            },
            "semantic_domain": "order",
            "intent": "cancel_order",
            "escalated": False,
        }

    elif "earbuds" in clean or "warranty" in clean or "product" in clean:
        return {
            "response": "The wireless earbuds include a 1-year manufacturer warranty covering internal defects. Accidental physical damage is not covered.",
            "pending_approval": None,
            "workflow_state": {
                "active_domain": "product",
                "state_revision": 2,
                "session_id": session_id,
                "customer_id": customer_id,
                "turn_count": 2,
                "product_state": {"domain_status": "resolved"},
            },
            "semantic_domain": "product",
            "intent": "product_warranty",
            "escalated": False,
        }

    # Default fallback
    return {
        "response": f"I understand: '{last_msg}'. How else may I assist you today?",
        "pending_approval": None,
        "workflow_state": {
            "active_domain": "general",
            "state_revision": 1,
            "session_id": session_id,
            "customer_id": customer_id,
            "turn_count": 1,
        },
        "semantic_domain": "general",
        "intent": "faq",
        "escalated": False,
    }

chat_handler_module.domain_support_graph.ainvoke = mock_graph_ainvoke
chat_handler_module.get_pending_handoff = lambda *_: None
chat_handler_module.complete_pending_handoff = lambda *_: None


# ──────────────────────────────────────────────
# Test Helper Routes
# ──────────────────────────────────────────────

@app.get("/health", tags=["system"])
async def e2e_health_check():
    """Fast health check for E2E webServer probe."""
    return {"status": "healthy", "service": "e2e-backend", "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/api/test/e2e/order-triage-prerequisite")
def order_triage_prerequisite():
    if demo_gateway is None:
        raise HTTPException(503, "Configure TEST_DEMO_POSTGREST_PORT and TEST_DEMO_GATEWAY_SECRET.")

    try:
        customers = demo_gateway.table("customers").select("id,name").eq("email", "demo03@example.test").execute().data
        if customers != [{"id": 3, "name": "Mira"}]:
            raise HTTPException(503, "The disposable gateway seed is missing Mira (demo03@example.test).")
        result = demo_gateway.rpc("order_triage", {
            "p_customer_id": customers[0]["id"], "p_session_id": str(uuid.uuid4()),
            "p_request_id": None, "p_revision": None, "p_action": {"kind": "open"},
        }).execute().data
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Order triage gateway preflight failed")
        raise HTTPException(503, "Could not query the disposable PostgREST gateway or its order_triage RPC.") from exc

    if not isinstance(result, dict) or result.get("status") != "ok":
        raise HTTPException(503, "The disposable gateway returned an invalid order_triage response.")
    orders = result.get("orders") or []
    if not any(
        order["id"] == 7 and order["status"] == "delivered"
        and order["items"] == ["BassBuds TWS", "USB-C Ethernet Hub"]
        for order in orders
    ):
        raise HTTPException(503, "The disposable gateway seed is missing Mira's delivered D07 basket.")
    return {"status": "ready"}


@app.get("/api/test/e2e/claim-photo-receipts/{claim_id}")
def claim_photo_receipt_count(claim_id: uuid.UUID):
    """Check committed receipts on the disposable browser-test database."""
    if demo_gateway is None:
        raise HTTPException(503, "Configure the disposable demo gateway first.")
    try:
        target = validate_demo_database_url(settings.database_dsn)
        with closing(_connect_validated_target(target)) as conn:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM public.claim_photo_receipts WHERE claim_id = %s", (str(claim_id),))
                count, = cur.fetchone()
    except Exception as exc:
        raise HTTPException(
            503, "Set DATABASE_URL to the loopback intellisupport_demo database with the claim photo schema.",
        ) from exc
    return {"count": count}


@app.post("/api/test/e2e/delivery-order")
def create_delivery_order():
    """Create an isolated copy of Mira's delivered order for the browser dispute cases."""
    if demo_gateway is None:
        raise HTTPException(503, "Configure the disposable demo gateway first.")
    target = validate_demo_database_url(settings.database_dsn)
    with closing(_connect_validated_target(target)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO public.orders
                   (customer_id, product_id, order_date, status, shipped_at, delivered_at, tracking_number)
               SELECT customer_id, product_id, order_date, status, shipped_at, delivered_at, %s
               FROM public.orders WHERE id = 7 AND customer_id = 3 RETURNING id""",
            (f"DELIVERY-E2E-{uuid.uuid4()}",),
        )
        order, = cur.fetchone()
    return {"order_id": order}


@app.post("/api/test/e2e/delivery-order/{order_id}/in-transit")
def move_test_order_in_transit(order_id: int):
    if demo_gateway is None:
        raise HTTPException(503, "Configure the disposable demo gateway first.")
    target = validate_demo_database_url(settings.database_dsn)
    with closing(_connect_validated_target(target)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.orders SET status = 'shipped', delivered_at = NULL
               WHERE id = %s AND customer_id = 3 AND tracking_number LIKE 'DELIVERY-E2E-%%'""",
            (order_id,),
        )
        if cur.rowcount != 1:
            raise HTTPException(404, "No matching disposable order.")
    return {"status": "shipped"}



@app.post("/api/test/e2e/staff-evidence/{receipt_id}")
def prepare_staff_evidence(
    receipt_id: uuid.UUID, complete: bool = False, routing_outcome: Literal["specialist", "verified"] | None = None,
):
    """Prepare staff evidence or route a completed D07 review using deterministic vision findings."""
    if demo_gateway is None:
        raise HTTPException(503, "Configure the disposable demo gateway first.")
    from psycopg2.extras import Json
    from app import claim_photo_authenticity, claim_photo_routing, claim_photo_verification, claim_photo_vision
    from app.claim_photo_report import report_input_parameters

    dsn = settings.database_dsn
    target = validate_demo_database_url(dsn)
    with closing(_connect_validated_target(target)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """SELECT ticket.id, chat.id, chat.session_id, claim.id
               FROM public.claim_photo_receipts receipt
               JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
               JOIN public.conversations chat ON chat.id = claim.conversation_id
               JOIN public.tickets ticket ON ticket.order_id = claim.order_id AND ticket.customer_id = claim.customer_id
               WHERE receipt.id = %s AND claim.order_id = 7 AND claim.customer_id = 3
                 AND ticket.subject = 'Ear tips missing'""",
            (str(receipt_id),),
        )
        match = cur.fetchone()
        if match is None:
            raise HTTPException(404, "No disposable D07 receipt matches the test fixture.")
        ticket_id, chat_id, session_id, claim_id = match
        if routing_outcome is None:
            cur.execute("UPDATE public.conversations SET ticket_id = %s WHERE id = %s", (ticket_id, chat_id))
        cur.execute("SELECT id FROM public.tickets WHERE order_id = 5 AND subject = 'Tracking a dispatched phone'")
        empty_ticket_id, = cur.fetchone()
        if complete or routing_outcome:
            verified = routing_outcome == "verified"
            findings = {
                "product_model": {"status": "supported", "observation": "Photo 1 shows the BassBuds TWS label.",
                                  "photo_positions": [1]},
                "reported_issue": {
                    "status": "supported" if verified else "inconclusive",
                    "observation": ("Photo 1 shows the packaging and empty ear-tip compartment." if verified
                                    else "The ear tips are outside the frame."),
                    "photo_positions": [1],
                },
                "invoice_label": {"status": "inconclusive", "observation": "No packing slip is visible.",
                                  "photo_positions": []},
            }
            cur.execute(
                """INSERT INTO public.claim_photo_vision_checks
                   (analysis_version, receipt_id, model_id, status, completed_at, findings)
                   VALUES (%s, %s, 'e2e-fake-vision', 'complete', clock_timestamp(), %s)
                   ON CONFLICT (analysis_version, receipt_id) DO NOTHING""",
                (claim_photo_vision.ANALYSIS_VERSION, str(receipt_id), Json(findings)),
            )
    if complete or routing_outcome:
        detector = claim_photo_authenticity.LocalMetadataDetector()
        fingerprint = claim_photo_verification.run_batch(dsn, batch_size=100)
        authenticity = claim_photo_authenticity.run_batch(dsn, detector, batch_size=100)
        if fingerprint.failed or authenticity.failed:
            raise HTTPException(503, "The disposable D07 checks could not be completed.")
        if routing_outcome:
            with closing(_connect_validated_target(target)) as conn, conn, conn.cursor() as cur:
                if not claim_photo_routing._route_claim(
                    cur, claim_id, detector.identity, report_input_parameters(detector.identity), receipt_id=str(receipt_id),
                ):
                    raise HTTPException(503, "The disposable D07 receipt did not finish routing.")
            return evidence_handoff_state(receipt_id)
    return {"ticket_id": ticket_id, "session_id": session_id, "empty_ticket_id": empty_ticket_id}


@app.get("/api/test/e2e/evidence-handoff/{receipt_id}")
def evidence_handoff_state(receipt_id: uuid.UUID):
    """Inspect the stored D07 handoff and takeover through the disposable database."""
    if demo_gateway is None:
        raise HTTPException(503, "Configure the disposable demo gateway first.")
    from app.claim_photo_report import REPORT_VERSION

    target = validate_demo_database_url(settings.database_dsn)
    with closing(_connect_validated_target(target)) as conn:
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT chat.session_id, route.ticket_id, COALESCE(state.status, 'NONE'),
                          (SELECT count(*) FROM public.pending_handoffs h
                           WHERE h.session_id = chat.session_id AND h.customer_id = claim.customer_id
                             AND h.payload->>'claim_id' = claim.id::text)
                   FROM public.claim_photo_receipts receipt
                   JOIN public.order_triage_claims claim ON claim.id = receipt.claim_id
                   JOIN public.conversations chat ON chat.id = claim.conversation_id
                   LEFT JOIN public.claim_photo_review_routes route
                     ON route.receipt_id = receipt.id AND route.report_version = %s
                   LEFT JOIN public.session_escalation_state state ON state.session_id = chat.session_id
                   WHERE receipt.id = %s AND claim.order_id = 7 AND claim.customer_id = 3""",
                (REPORT_VERSION, str(receipt_id)),
            )
            row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "No disposable D07 receipt matches the test fixture.")
    session_id, ticket_id, takeover_status, handoff_count = row
    return {"session_id": session_id, "ticket_id": ticket_id, "takeover_status": takeover_status,
            "handoff_count": handoff_count}


@app.post("/api/test/e2e/reset")
async def test_reset(reset_approval_budget: bool = False, reset_order_help_budget: bool = False):
    """Reset session store and mutation counters."""
    if reset_approval_budget or reset_order_help_budget:
        with rate_limiter._LOCAL_LOCK:
            if reset_approval_budget:
                rate_limiter._LOCAL_EVENTS.pop("customer:1", None)
            if reset_order_help_budget:
                for customer_id in (3, 8):  # Mira and Ravi in the seeded demo.
                    rate_limiter._LOCAL_EVENTS.pop(f"customer:{customer_id}", None)
    session_store.clear()
    state_tracker["refund_calls"].clear()
    state_tracker["cancellation_calls"].clear()
    state_tracker["email_calls"].clear()
    state_tracker["simulated_outcome"] = None
    logger.info("[TEST CONTROL] Reset test state and in-memory sessions.")
    return {"status": "reset", "session_count": 0}


@app.get("/api/test/e2e/state")
async def test_get_state():
    """Inspect mutation call counts and state."""
    return {
        "refund_calls": state_tracker["refund_calls"],
        "cancellation_calls": state_tracker["cancellation_calls"],
        "email_calls": state_tracker["email_calls"],
        "simulated_outcome": state_tracker["simulated_outcome"],
        "active_sessions": list(session_store._sessions.keys()) if hasattr(session_store, "_sessions") else [],
    }


@app.post("/api/test/e2e/simulate")
async def test_simulate_outcome(outcome: Optional[str] = None):
    """Set simulated outcome for subsequent executions (failed, uncertain, expired, tampered, already_claimed)."""
    state_tracker["simulated_outcome"] = outcome
    logger.info(f"[TEST CONTROL] Set simulated outcome to: {outcome}")
    return {"simulated_outcome": outcome}


@app.post("/api/v1/auth/dev-login")
async def dev_login_override(email: str):
    """Deterministic dev-login without touching Supabase."""
    expiration = datetime.now(timezone.utc) + timedelta(minutes=60)
    payload = {
        "sub": "1",
        "role": "customer",
        "exp": expiration,
        "email": email,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm="HS256")
    return {"access_token": token, "token_type": "bearer"}


def run_server(host: str = "127.0.0.1", port: int = 8002):
    """Start uvicorn server."""
    logger.info(f"Starting E2E Test Server on http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    run_server()
