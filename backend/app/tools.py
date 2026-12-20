"""
Database Tools — Supabase operations that power both the MCP server and the FastAPI routes.

All tools are plain Python functions. They are used:
1. Directly by LangGraph graph nodes and REST API routes (in-process).
2. Exposed via MCP by db_server.py (as an MCP server process).
"""

import json
import httpx
from app.cancellation import Cancellation
import logging
import os
import sys
import platform
import re
from datetime import datetime, timezone
from dateutil.relativedelta import relativedelta

logger = logging.getLogger(__name__)

from supabase import create_client, Client
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.config import settings
from app.middleware.tracking import track_tool_call
from app.models import TicketStatus, TicketPriority, TicketType

# ──────────────────────────────────────────────
#  Supabase Client
# ──────────────────────────────────────────────
supabase: Client = create_client(settings.supabase_url, settings.supabase_key)


# ──────────────────────────────────────────────
#  Retry decorator for Supabase calls
# ──────────────────────────────────────────────
_supabase_retry = retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=5),
    retry=retry_if_exception_type((ConnectionError, TimeoutError, OSError, httpx.TransportError)),
    reraise=True,
)


# ──────────────────────────────────────────────
#  Input Validators
# ──────────────────────────────────────────────
def _read_with_retry(fn=None, *, unavailable=None):
    if fn is None:
        return lambda target: _read_with_retry(target, unavailable=unavailable)
    from functools import wraps

    read = _supabase_retry(fn)

    @wraps(fn)
    def call(*args, **kwargs):
        try:
            return read(*args, **kwargs)
        except (OSError, httpx.TransportError):
            logger.warning("%s unavailable after retries", fn.__name__)
            if unavailable:
                return json.dumps({"error": unavailable})
            return json.dumps({"error": "Lookup temporarily unavailable", "error_code": "lookup_failed"})
    return call


def _validate_positive_int(value: int, name: str) -> int:
    """Ensure a parameter is a positive integer."""
    if not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got: {value}")
    return value


def _validate_non_empty_str(value: str, name: str) -> str:
    """Ensure a parameter is a non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


# ──────────────────────────────────────────────
#  Customer Operations
# ──────────────────────────────────────────────

@track_tool_call("lookup_customer")
@_supabase_retry
def lookup_customer(identifier: str) -> str:
    """Look up a customer by name or email address."""
    try:
        identifier = _validate_non_empty_str(identifier, "identifier")
        response = supabase.table("customers").select("*").ilike("email", f"%{identifier}%").limit(5).execute()
        if not response.data:
            response = supabase.table("customers").select("*").ilike("name", f"%{identifier}%").limit(5).execute()
        if not response.data:
            return json.dumps([])
        return json.dumps(response.data, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("get_customer_by_id")
@_supabase_retry
def get_customer_by_id(customer_id: int) -> str:
    """Look up a customer strictly by their ID."""
    try:
        _validate_positive_int(customer_id, "customer_id")
        response = supabase.table("customers").select("*").eq("id", customer_id).execute()
        if not response.data:
            return json.dumps({"error": f"Customer #{customer_id} not found"})
        return json.dumps(response.data, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("get_customer_history")
@_supabase_retry
def get_customer_history(customer_id: int) -> str:
    """Get a customer's complete order and ticket history."""
    try:
        _validate_positive_int(customer_id, "customer_id")
        customer_resp = supabase.table("customers").select("id").eq("id", customer_id).execute()
        if not customer_resp.data:
            return json.dumps({"error": f"Customer #{customer_id} not found"})
        orders_resp = (
            supabase.table("orders")
            .select("*, products(name, category), order_items(line_number, quantity, products(name))")
            .eq("customer_id", customer_id).order("order_date", desc=True)
            .order("line_number", foreign_table="order_items").limit(10).execute()
        )
        tickets_resp = supabase.table("tickets").select("id, subject, type, status, priority, channel, satisfaction_rating, created_at").eq("customer_id", customer_id).order("created_at", desc=True).limit(10).execute()
        return json.dumps({
            "customer_id": customer_id,
            "recent_orders": orders_resp.data,
            "recent_tickets": tickets_resp.data,
        }, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("find_customer_support_cases")
@_supabase_retry
def find_customer_support_cases(
    customer_id: int,
    *,
    statuses: tuple[str, ...] = ("open", "in_progress", "pending_customer", "escalated"),
    created_since: str,
) -> str:
    """Return all active cases and an exact, independent recent-ticket count."""
    try:
        _validate_positive_int(customer_id, "customer_id")
        if not statuses or any(not isinstance(status, str) or not status for status in statuses):
            raise ValueError("statuses must contain one or more non-empty values")
        datetime.fromisoformat(created_since.replace("Z", "+00:00"))

        recent = (
            supabase.table("tickets")
            .select("id", count="exact", head=True)
            .eq("customer_id", customer_id)
            .gte("created_at", created_since)
            .execute()
        )
        if type(recent.count) is not int or recent.count < 0:
            raise ValueError("Recent ticket count unavailable")

        cases = []
        before_id = None
        while True:
            query = (
                supabase.table("tickets")
                .select("id, subject, type, status, priority, created_at, updated_at, order_id")
                .eq("customer_id", customer_id)
                .in_("status", list(statuses))
                .order("id", desc=True)
                .limit(100)
            )
            if before_id is not None:
                query = query.lt("id", before_id)
            page = query.execute().data
            if not isinstance(page, list):
                raise ValueError("Active ticket response is not a list")
            if not page:
                break
            next_id = page[-1]["id"]
            if type(next_id) is not int or (before_id is not None and next_id >= before_id):
                raise ValueError("Active ticket pagination did not advance")
            cases.extend(page)
            before_id = next_id

        cases.sort(key=lambda case: case["created_at"] or "", reverse=True)
        return json.dumps({"customer_id": customer_id, "cases": cases, "recent_count": recent.count})
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("get_chat_history")
@_supabase_retry
def get_chat_history(customer_id: int) -> str:
    """Get past chat conversations for a customer."""
    try:
        _validate_positive_int(customer_id, "customer_id")
        response = supabase.table("conversations").select("session_id, started_at, escalated, transcript").eq("customer_id", customer_id).order("started_at", desc=True).limit(5).execute()
        if not response.data:
            return json.dumps({"message": f"No previous chat history found for Customer #{customer_id}"})
        return json.dumps(response.data, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})

# ──────────────────────────────────────────────
#  Ticket Operations
# ──────────────────────────────────────────────

@track_tool_call("get_ticket")
@_read_with_retry
def get_ticket(ticket_id: int, customer_id: int | None = None) -> str:
    """Get details of a specific ticket, including updates."""
    try:
        _validate_positive_int(ticket_id, "ticket_id")
        query = supabase.table("tickets").select("*, customers(name, email)").eq("id", ticket_id)
        if customer_id is not None:
            _validate_positive_int(customer_id, "customer_id")
            query = query.eq("customer_id", customer_id)
        rows = query.execute().data
        if not isinstance(rows, list):
            raise ValueError("Unexpected ticket lookup result")
        if not rows:
            return json.dumps({"error": f"Ticket #{ticket_id} not found", "error_code": "not_found"})

        ticket = rows[0]
        if customer_id is not None and ticket.get("customer_id") != customer_id:
            return json.dumps({"error": f"Ticket #{ticket_id} not found", "error_code": "not_found"})

        return json.dumps(ticket, indent=2)
    except (OSError, httpx.TransportError):
        raise
    except Exception:
        return json.dumps({"error": "Ticket lookup failed", "error_code": "lookup_failed"})


def get_pending_handoff(customer_id: int, client_request_id: str) -> dict | None:
    """Read the outstanding handoff for an authenticated customer's turn."""
    response = supabase.rpc("get_pending_handoff", {
        "p_customer_id": customer_id, "p_client_request_id": client_request_id,
    }).execute()
    return response.data


def complete_pending_handoff(customer_id: int, client_request_id: str) -> None:
    """Acknowledge a confirmed handoff in the ticket transaction's recovery record."""
    supabase.rpc("complete_pending_handoff", {
        "p_customer_id": customer_id, "p_client_request_id": client_request_id,
    }).execute()


@track_tool_call("create_ticket")
@_supabase_retry
def create_ticket(
    customer_id: int,
    subject: str,
    description: str,
    ticket_type: str = "inquiry",
    priority: str = "medium",
    channel: str = "chat",
    order_id: int | None = None,
    client_request_id: str | None = None,
    pending_handoff: dict | None = None,
) -> str:
    """Create a new support ticket for a customer."""
    try:
        _validate_positive_int(customer_id, "customer_id")
        subject = _validate_non_empty_str(subject, "subject")
        description = _validate_non_empty_str(description, "description")
        try:
            type_enum = TicketType(ticket_type)
        except ValueError:
            return json.dumps({"error": f"Invalid ticket_type, must be one of: {[e.value for e in TicketType]}"})

        try:
            priority_enum = TicketPriority(priority)
        except ValueError:
            return json.dumps({"error": f"Invalid priority, must be one of: {[e.value for e in TicketPriority]}"})

        data = {
            "subject": subject,
            "description": description,
            "type": type_enum.value,
            "status": TicketStatus.OPEN.value,
            "priority": priority_enum.value,
            "channel": channel,
        }
        if order_id:
            data["order_id"] = order_id
            
        if not client_request_id:
            return json.dumps({"error": "client_request_id is required for mutating operations"})
            
        if pending_handoff is not None:
            data["pending_handoff"] = pending_handoff

        import hashlib
        payload_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        
        from app.notification_identity import SourceEventIdentity, LogicalNotificationIdentity, NotificationType, RecipientIdentity
        source_event = SourceEventIdentity.from_ticket_creation(customer_id, client_request_id)
        recipient = RecipientIdentity.customer(customer_id)
        logical_identity = LogicalNotificationIdentity(
            source_event=source_event,
            notification_type=NotificationType.TICKET_CREATED,
            recipient=recipient
        )

        outbox_payload_template = {
            "subject": subject,
            "description": description,
            "priority": priority_enum.value,
        }

        # Outbox pattern: transactional emission of notification event alongside ticket mutation
        rpc_params = {
            "p_customer_id": customer_id,
            "p_client_request_id": client_request_id,
            "p_operation_type": "create_ticket",
            "p_canonical_target": "new",
            "p_payload_hash": payload_hash,
            "p_payload": data,
            "p_outbox_logical_identity_hash": logical_identity.get_hash(),
            "p_outbox_source_event_id": source_event.source_event_id,
            "p_outbox_notification_type": NotificationType.TICKET_CREATED.value,
            "p_outbox_recipient_identity": recipient.principal,
            "p_outbox_payload_template": outbox_payload_template
        }
        
        response = supabase.rpc("execute_ticket_mutation_with_outbox", rpc_params).execute()
        
        if not response.data:
            return json.dumps({"error": "Failed to create ticket: RPC returned no data"})
            
        result = response.data
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("update_ticket")
@_supabase_retry
def update_ticket(
    ticket_id: int,
    status: str = None,
    priority: str = None,
    resolution: str = None,
    assigned_agent: str = None,
    satisfaction_rating: int = None,
    customer_id: int | None = None,
    description_append: str | None = None,
    order_id: int | None = None,
    client_request_id: str | None = None,
) -> str:
    """Update a ticket's status, priority, resolution, or assigned agent."""
    try:
        _validate_positive_int(ticket_id, "ticket_id")
        if not client_request_id:
            return json.dumps({"error": "client_request_id is required for mutating operations"})

        # Enforce customer ownership and fetch description for append
        existing_desc = ""
        if customer_id is not None:
            existing = supabase.table("tickets").select("customer_id, description").eq("id", ticket_id).execute()
            if not existing.data or existing.data[0].get("customer_id") != customer_id:
                return json.dumps({"error": f"Ticket #{ticket_id} not found or does not belong to you"})
            existing_desc = existing.data[0].get("description", "")
        else:
            existing = supabase.table("tickets").select("description").eq("id", ticket_id).execute()
            if existing.data:
                existing_desc = existing.data[0].get("description", "")

        updates = {}
        if status:
            try:
                status_enum = TicketStatus(status)
            except ValueError:
                return json.dumps({"error": f"Invalid status, must be one of: {[e.value for e in TicketStatus]}"})
            updates["status"] = status_enum.value
            if status_enum == TicketStatus.CLOSED:
                updates["closed_at"] = datetime.now(timezone.utc).isoformat()
        if priority:
            try:
                priority_enum = TicketPriority(priority)
            except ValueError:
                return json.dumps({"error": f"Invalid priority, must be one of: {[e.value for e in TicketPriority]}"})
            updates["priority"] = priority_enum.value
        if resolution:
            updates["resolution"] = resolution
        if assigned_agent:
            updates["assigned_agent"] = assigned_agent
        if satisfaction_rating is not None:
            updates["satisfaction_rating"] = satisfaction_rating
            
        if order_id is not None:
            updates["order_id"] = order_id
            
        if description_append:
            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            updates["description"] = f"{existing_desc}\n\n--- Update ({timestamp}) ---\n{description_append}"

        if not updates and not description_append and not order_id:
            return json.dumps({"error": "No fields to update"})
            
        payload = {}
        if status: payload["status"] = updates.get("status")
        if priority: payload["priority"] = updates.get("priority")
        if resolution: payload["resolution"] = resolution
        if assigned_agent: payload["assigned_agent"] = assigned_agent
        if satisfaction_rating is not None: payload["satisfaction_rating"] = satisfaction_rating
        if order_id is not None: payload["order_id"] = order_id
        if description_append: payload["description_append"] = description_append

        import hashlib
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        
        rpc_params = {
            "p_customer_id": customer_id,  # Might be None for agents
            "p_client_request_id": client_request_id,
            "p_operation_type": "update_ticket",
            "p_canonical_target": str(ticket_id),
            "p_payload_hash": payload_hash,
            "p_payload": payload
        }
        
        is_closing = (status and TicketStatus(status) == TicketStatus.CLOSED)
        if is_closing:
            # The outbox identity will be completely generated inside the SQL wrapper
            # to guarantee it uses the transactionally locked authoritative customer_id.
            outbox_payload_template = {
                "resolution": resolution or "",
            }
            rpc_params.update({
                "p_outbox_logical_identity_hash": "GENERATED_IN_SQL",
                "p_outbox_source_event_id": "GENERATED_IN_SQL",
                "p_outbox_notification_type": "TICKET_RESOLVED",
                "p_outbox_recipient_identity": "GENERATED_IN_SQL",
                "p_outbox_payload_template": outbox_payload_template
            })
        else:
            rpc_params.update({
                "p_outbox_logical_identity_hash": None,
                "p_outbox_source_event_id": None,
                "p_outbox_notification_type": None,
                "p_outbox_recipient_identity": None,
                "p_outbox_payload_template": None
            })
            
        response = supabase.rpc("execute_ticket_mutation_with_outbox", rpc_params).execute()
        
        if not response.data:
            return json.dumps({"error": f"Ticket #{ticket_id} not found or update failed: RPC returned no data"})
            
        result = response.data
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("send_ticket_email_to_customer")
@_supabase_retry
def send_ticket_email_to_customer(
    customer_email: str,
    customer_name: str,
    ticket_id: int,
    subject: str,
    message_content: str,
    customer_id: int | None = None,
    client_request_id: str | None = None,
) -> str:
    """Send an email to the customer with an update regarding their ticket."""
    try:
        _validate_positive_int(ticket_id, "ticket_id")
        
        if customer_id is None:
            return json.dumps({"error": "Customer ID is required for sending emails"})
        if not client_request_id:
            return json.dumps({"error": "client_request_id is required for mutating operations"})
            
        payload = {
            "template": "CUSTOM_TICKET_EMAIL",
            "customer_id": customer_id,
            "ticket_id": ticket_id,
            "subject": subject,
            "message_content": message_content,
            "recipient_email": customer_email
        }
        
        import hashlib
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        
        from app.notification_identity import SourceEventIdentity, LogicalNotificationIdentity, NotificationType, RecipientIdentity
        source_event = SourceEventIdentity.from_custom_email(customer_id, client_request_id)
        recipient = RecipientIdentity.customer(customer_id)
        logical_identity = LogicalNotificationIdentity(
            source_event=source_event,
            notification_type=NotificationType.CUSTOM_EMAIL,
            recipient=recipient
        )
            
        rpc_params = {
            "p_customer_id": customer_id,
            "p_client_request_id": client_request_id,
            "p_ticket_id": ticket_id,
            "p_recipient_email": customer_email,
            "p_payload": payload,
            "p_payload_hash": payload_hash,
            "p_outbox_logical_identity_hash": logical_identity.get_hash(),
            "p_outbox_source_event_id": source_event.source_event_id,
            "p_outbox_notification_type": NotificationType.CUSTOM_EMAIL.value,
            "p_outbox_recipient_identity": recipient.principal
        }
        
        response = supabase.rpc("enqueue_custom_email_outbox_event", rpc_params).execute()
        
        if not response.data:
            return json.dumps({"error": f"Failed to enqueue custom email for ticket #{ticket_id}: RPC returned no data"})
            
        result = response.data
        if "error" in result:
            pass # Pass through the error, such as IdempotencyConflict
            
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Payment Operations
# ──────────────────────────────────────────────

@track_tool_call("get_payment_record")
@_read_with_retry(unavailable="Payment verification is temporarily unavailable")
def get_payment_record(order_id: int, customer_id: int | None = None) -> str:
    """Return a minimal customer-scoped payment ledger record for an order."""
    try:
        _validate_positive_int(order_id, "order_id")
        try:
            response = (
                supabase.table("payment_records")
                .select("order_id, customer_id, transaction_reference, status, amount, currency, payment_method, processed_at")
                .eq("order_id", order_id)
                .limit(1)
                .execute()
            )
        except (OSError, httpx.TransportError):
            raise
        except Exception:
            logger.exception("Payment ledger lookup failed")
            return json.dumps({"error": "Payment verification is temporarily unavailable"})

        if not response.data or (
            customer_id is not None and response.data[0].get("customer_id") != customer_id
        ):
            return json.dumps({"error": "No verified payment record is available"})
        return json.dumps(response.data[0], indent=2)
    except (OSError, httpx.TransportError):
        raise
    except Exception:
        return json.dumps({"error": "Payment verification is temporarily unavailable"})


# ──────────────────────────────────────────────
#  Order Operations
# ──────────────────────────────────────────────

@track_tool_call("track_order")
@_read_with_retry
def track_order(order_id: int, customer_id: int | None = None) -> str:
    """Track the current status and delivery information of an order."""
    try:
        _validate_positive_int(order_id, "order_id")
        response = supabase.table("orders").select("*, products(name, category, price), customers(name)").eq("id", order_id).execute()
        if not response.data:
            return json.dumps({"error": f"Order #{order_id} not found"})
            
        # Enforce customer ownership
        if customer_id is not None and response.data[0].get("customer_id") != customer_id:
            return json.dumps({"error": f"Order #{order_id} not found or does not belong to you"})
            
        return json.dumps(response.data[0], indent=2)
    except (OSError, httpx.TransportError):
        raise
    except Exception:
        return json.dumps({"error": "Order lookup failed", "error_code": "lookup_failed"})


@track_tool_call("cancel_order")
@_supabase_retry
def cancel_order(order_id: int, customer_id: int | None = None, client_request_id: str | None = None,
                 *, reason: str | None = None, explanation: str | None = None) -> str:
    """Cancel an active, unshipped order through the idempotent database operation."""
    submitted = False
    try:
        if not client_request_id:
            return json.dumps({"error": "client_request_id is required for mutating operations"})
            
        _validate_positive_int(order_id, "order_id")
        response = supabase.table("orders").select("customer_id").eq("id", order_id).execute()
        owner = response.data[0].get("customer_id") if response.data else None
        if owner is None or (customer_id is not None and owner != customer_id):
            return json.dumps({
                "error": f"Order #{order_id} not found or does not belong to you. Check your order number in Order help.",
            })
            
        # Omitted identity is supported by staff-only callers. Customer chat always
        # passes the authenticated identity, which the database checks under lock.
        actual_customer_id = customer_id if customer_id is not None else owner

        try:
            details = Cancellation(reason=reason, explanation=explanation)
        except ValueError:
            return json.dumps({"error": "Choose a cancellation reason and explain Other."})
        payload = {"status": "cancelled", **details.model_dump(exclude_none=True)}
            
        import hashlib
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        
        rpc_params = {
            "p_customer_id": actual_customer_id,
            "p_client_request_id": client_request_id,
            "p_operation_type": "cancel_order",
            "p_canonical_target": str(order_id),
            "p_payload_hash": payload_hash,
            "p_payload": payload
        }
        
        submitted = True
        rpc_resp = supabase.rpc("execute_idempotent_operation", rpc_params).execute()
        
        if not isinstance(rpc_resp.data, dict) or not rpc_resp.data:
            return json.dumps({"uncertain": True})
            
        result = rpc_resp.data
        if "error" not in result:
            result["message"] = f"Order #{order_id} has been cancelled"
        return json.dumps(result)
    except Exception:
        if submitted:
            return json.dumps({"uncertain": True})
        return json.dumps({"error": "Order verification is temporarily unavailable."})


@track_tool_call("process_refund")
@_supabase_retry
def process_refund(order_id: int, customer_id: int | None = None, client_request_id: str | None = None) -> str:
    """Check the idempotent refund result for an owned order."""
    try:
        if not client_request_id:
            return json.dumps({"error": "client_request_id is required for mutating operations"})
            
        _validate_positive_int(order_id, "order_id")
        response = supabase.table("orders").select("status, customer_id").eq("id", order_id).execute()
        if not response.data:
            return json.dumps({"error": f"Order #{order_id} not found"})
            
        order_record = response.data[0]

        # Enforce customer ownership if customer_id is supplied
        if customer_id is not None and order_record.get("customer_id") != customer_id:
            return json.dumps({"error": f"Order #{order_id} not found or does not belong to you"})
            
        actual_customer_id = order_record.get("customer_id")
        if actual_customer_id is None:
            return json.dumps({"error": f"Order #{order_id} has no associated customer"})

        payload = {"status": "refunded"}
            
        import hashlib
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        
        rpc_params = {
            "p_customer_id": actual_customer_id,
            "p_client_request_id": client_request_id,
            "p_operation_type": "process_refund",
            "p_canonical_target": str(order_id),
            "p_payload_hash": payload_hash,
            "p_payload": payload
        }
        
        rpc_resp = supabase.rpc("execute_idempotent_operation", rpc_params).execute()
        
        if not rpc_resp.data:
            return json.dumps({"error": f"Failed to refund order #{order_id}: RPC returned no data"})
            
        result = rpc_resp.data
        if result.get("status") == "success" and "error" not in result:
            # Historical success rows record an order flag, without provider confirmation.
            return json.dumps({"error": "Refund could not be verified; payment specialist review required"})
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Product / Inventory
# ──────────────────────────────────────────────

@track_tool_call("check_inventory")
@_supabase_retry
def check_inventory(product_name: str) -> str:
    """Check if a specific product is in stock and get its details."""
    try:
        product_name = _validate_non_empty_str(product_name, "product_name")
        response = supabase.table("products").select("*").ilike("name", f"%{product_name}%").limit(5).execute()
        if not response.data:
            return json.dumps({"error": f"No products found matching '{product_name}'"})
        return json.dumps(response.data, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("list_all_products")
@_supabase_retry
def list_all_products() -> str:
    """List all available products in the catalog. Does not include stock quantity."""
    try:
        response = supabase.table("products").select("id, name, category, price, description").execute()
        if not response.data:
            return json.dumps({"error": "No products found in catalog"})
        return json.dumps(response.data, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Warranty Operations
# ──────────────────────────────────────────────

# Injectable clock for deterministic tests
def _CLOCK():
    return datetime.now(timezone.utc)

def _parse_warranty_duration(description: str) -> relativedelta | None:
    """Deterministically parse warranty duration from product description."""
    if not description:
        return None
    # Match patterns like "1-year", "6-month", "2 year"
    match = re.search(r"(\d+)[-\s](year|month)s?\b", description, re.IGNORECASE)
    if not match:
        return None
    val = int(match.group(1))
    unit = match.group(2).lower()
    if unit == "year":
        return relativedelta(years=val)
    elif unit == "month":
        return relativedelta(months=val)
    return None

@_supabase_retry
def _check_warranty_status_impl(customer_id: int, product_name: str = None, order_id: int = None):
    """Internal implementation of warranty check with DB retries."""
    from app.models import WarrantyStatusResult, WarrantyStatus
    if not isinstance(customer_id, int) or customer_id <= 0:
        return WarrantyStatusResult(status=WarrantyStatus.INVALID_CUSTOMER, reason="Invalid customer ID")

    if order_id is None and not product_name:
        return WarrantyStatusResult(
            status=WarrantyStatus.INVALID_REQUEST,
            reason="Must provide either order_id or product_name"
        )

    # Query orders for this customer
    query = supabase.table("orders").select("id, customer_id, order_date, products(id, name, description)").eq("customer_id", customer_id)
    if order_id is not None:
        query = query.eq("id", order_id)

    resp = query.execute()
    if not resp.data:
        return WarrantyStatusResult(
            status=WarrantyStatus.NOT_FOUND,
            reason="Order not found or does not belong to customer"
        )

    matches = resp.data

    # Filter by product_name if order_id was not provided
    if product_name and order_id is None:
        pname_lower = product_name.lower()
        matches = [
            o for o in matches 
            if o.get("products") and pname_lower in o["products"].get("name", "").lower()
        ]

    if not matches:
        return WarrantyStatusResult(
            status=WarrantyStatus.NOT_FOUND,
            reason="No matching product purchase found"
        )
    
    if len(matches) > 1:
        return WarrantyStatusResult(
            status=WarrantyStatus.AMBIGUOUS,
            reason="Multiple purchases match the product name. Please provide an order_id."
        )

    order = matches[0]
    
    # Explicit secondary validation to prevent cross-customer data leakage
    if order.get("customer_id") and order.get("customer_id") != customer_id:
        return WarrantyStatusResult(
            status=WarrantyStatus.NOT_FOUND,
            reason="Order not found or does not belong to customer"
        )

    prod = order.get("products") or {}
    
    desc = prod.get("description", "")
    duration = _parse_warranty_duration(desc)
    
    order_date_str = order.get("order_date")
    if not order_date_str:
        return WarrantyStatusResult(status=WarrantyStatus.MISSING_DATA, reason="Order is missing order_date")
        
    purchase_date = datetime.fromisoformat(order_date_str)
    if purchase_date.tzinfo is None:
        purchase_date = purchase_date.replace(tzinfo=timezone.utc)

    if not duration:
        return WarrantyStatusResult(
            status=WarrantyStatus.MISSING_DATA,
            eligible_purchase=True,
            customer_id=customer_id,
            order_id=order["id"],
            product_id=prod.get("id"),
            product_name=prod.get("name"),
            purchase_date=purchase_date,
            reason="Warranty duration could not be parsed from product description"
        )

    expiry = purchase_date + duration
    now = _CLOCK()
    # Ensure 'now' is timezone aware
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    status = WarrantyStatus.ACTIVE if now < expiry else WarrantyStatus.EXPIRED

    return WarrantyStatusResult(
        status=status,
        eligible_purchase=True,
        customer_id=customer_id,
        order_id=order["id"],
        product_id=prod.get("id"),
        product_name=prod.get("name"),
        purchase_date=purchase_date,
        warranty_period=re.search(r"(\d+)[-\s](year|month)s?\b", desc, re.IGNORECASE).group(0),
        warranty_expiry=expiry,
        reason=f"Warranty expires on {expiry.strftime('%Y-%m-%d')}"
    )

@track_tool_call("check_warranty_status")
def check_warranty_status(customer_id: int, product_name: str = None, order_id: int = None):
    """Deterministically check warranty status for a customer's purchase."""
    from app.models import WarrantyStatusResult, WarrantyStatus
    try:
        return _check_warranty_status_impl(customer_id, product_name, order_id)
    except Exception as e:
        return WarrantyStatusResult(
            status=WarrantyStatus.DB_ERROR,
            reason=f"Sanitized database error: {type(e).__name__}"
        )


# ──────────────────────────────────────────────
#  Dashboard / Analytics
# ──────────────────────────────────────────────

@track_tool_call("get_dashboard_stats")
@_supabase_retry
def get_dashboard_stats() -> str:
    """Get aggregated dashboard statistics from the database."""
    try:
        data = supabase.rpc("get_ticket_statistics", {}).execute().data
        if not isinstance(data, dict) or "total_tickets" not in data:
            raise ValueError("Missing ticket statistics")
        return json.dumps(data)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Web Search (simple DuckDuckGo)
# ──────────────────────────────────────────────

@track_tool_call("web_search")
def web_search(query: str, num_results: int = 5) -> str:
    """Search the web using DuckDuckGo Instant Answer API."""
    import urllib.request
    import urllib.parse

    try:
        query = _validate_non_empty_str(query, "query")
        num_results = min(num_results, 10)
        encoded_query = urllib.parse.quote(query)
        url = f"https://api.duckduckgo.com/?q={encoded_query}&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Adi/1.0"})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))

        results = []
        if data.get("AbstractText"):
            results.append({
                "title": data.get("Heading", ""),
                "snippet": data["AbstractText"],
                "source": data.get("AbstractURL", ""),
                "type": "abstract",
            })
        for topic in data.get("RelatedTopics", [])[:num_results]:
            if isinstance(topic, dict) and topic.get("Text"):
                results.append({
                    "title": topic.get("Text", "")[:100],
                    "snippet": topic.get("Text", ""),
                    "source": topic.get("FirstURL", ""),
                    "type": "related",
                })
        if not results:
            return json.dumps({
                "message": f"No direct results found for '{query}'.",
                "suggestion": "Try rephrasing the search query.",
            })
        return json.dumps(results[:num_results], indent=2)
    except Exception as e:
        return json.dumps({"error": f"Web search failed: {str(e)}"})


@track_tool_call("search_manufacturer_warranty")
def search_manufacturer_warranty(manufacturer: str, customer_query: str) -> str:
    """
    Search for official warranty support information for a verified manufacturer.
    
    POLICY ENFORCEMENT:
    Manufacturer identity must come from an authoritative DB field or explicit customer statement.
    Guessing from product names is strictly forbidden.
    """
    try:
        manufacturer = _validate_non_empty_str(manufacturer, "manufacturer")
        customer_query = _validate_non_empty_str(customer_query, "customer_query")
        
        # Enforce Manufacturer Security: The manufacturer must be explicitly in the customer's query
        # since we currently lack an authoritative DB field for manufacturer.
        if manufacturer.lower() not in customer_query.lower():
            return json.dumps({
                "error": "POLICY_VIOLATION",
                "message": f"Manufacturer '{manufacturer}' was not explicitly provided by the customer. Inference is forbidden."
            })
            
        # If there is currently no trustworthy implementation capable of enforcing the web search safety,
        # DO NOT fake it. Create the policy/interface and clearly mark the capability as not yet executable.
        return json.dumps({
            "error": "NOT_YET_EXECUTABLE",
            "message": "Web search for manufacturer support is currently disabled pending trustworthy search policy implementation."
        })
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Customer Listing
# ──────────────────────────────────────────────

@track_tool_call("get_all_customers")
@_supabase_retry
def get_all_customers(limit: int = 50, offset: int = 0) -> str:
    """Get all customers with pagination."""
    try:
        response = (
            supabase.table("customers")
            .select("*, tickets(id, status), orders(id, status)")
            .order("created_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
        )
        customers = []
        for c in response.data:
            tickets = c.pop("tickets", [])
            orders = c.pop("orders", [])
            c["total_tickets"] = len(tickets)
            c["open_tickets"] = sum(1 for t in tickets if t.get("status") == "open")
            c["total_orders"] = len(orders)
            customers.append(c)
        return json.dumps(customers, indent=2)
    except Exception as e:
        return json.dumps({"error": str(e)})


@track_tool_call("get_all_tickets")
@_read_with_retry
def get_all_tickets(limit: int = 50, offset: int = 0, status: str = None) -> str:
    """Get all tickets with optional status filter."""
    try:
        query = (
            supabase.table("tickets")
            .select("*, customers(name, email)")
            .order("created_at", desc=True)
        )
        if status:
            query = query.eq("status", status)
        response = query.range(offset, offset + limit - 1).execute()
        return json.dumps(response.data, indent=2)
    except (OSError, httpx.TransportError):
        raise
    except Exception as e:
        return json.dumps({"error": str(e)})


# ──────────────────────────────────────────────
#  Admin / System Health
# ──────────────────────────────────────────────

def check_llm_health() -> dict:
    """Report local configuration and the last observed provider success."""
    from app.llm_factory import last_bedrock_success, last_provider_success, resolve_model

    current_model = resolve_model()
    if settings.llm_provider == "bedrock":
        info = {"provider": "bedrock", "model": current_model, "region": settings.aws_region}
        if not current_model.strip() or not settings.aws_region.strip():
            return {**info, "status": "unhealthy", "error": "Bedrock requires AWS_REGION and LLM_MODEL"}
        checked_at = last_bedrock_success(current_model, settings.aws_region)
        if checked_at:
            return {**info, "status": "healthy", "checked_at": checked_at}
        return {**info, "status": "configured"}

    if not settings.vertex_project_id or not settings.vertex_location:
        return {
            "status": "unhealthy",
            "error": "Vertex AI configuration missing (VERTEX_PROJECT_ID or VERTEX_LOCATION not set)",
            "provider": "vertex",
        }
    checked_at = last_provider_success(current_model, settings.vertex_project_id, settings.vertex_location)
    return {
        "status": "healthy" if checked_at else "configured",
        "provider": "vertex",
        "model": current_model,
        "project_id": settings.vertex_project_id,
        "location": settings.vertex_location,
        **({"checked_at": checked_at} if checked_at else {}),
    }


def check_vectordb_health() -> dict:
    """Check if Pinecone is accessible."""
    try:
        from pinecone import Pinecone
        pc = Pinecone(api_key=settings.pinecone_api_key)
        index = pc.Index(settings.pinecone_index_name)
        stats = index.describe_index_stats()
        return {
            "status": "healthy",
            "provider": "pinecone",
            "index": settings.pinecone_index_name,
            "total_vectors": stats.get("total_vector_count", 0),
        }
    except Exception as e:
        return {"status": "unhealthy", "error": str(e)}


def check_supabase_health() -> dict:
    """Check if Supabase is accessible."""
    try:
        supabase.table("customers").select("id").limit(1).execute()
        return {
            "status": "healthy",
            "url": settings.supabase_url,
            "test_query": "OK",
        }
    except Exception as e:
        return {"status": "unhealthy", "error": str(e), "url": settings.supabase_url}


def get_system_info() -> dict:
    """Get system information for the admin dashboard."""
    from langsmith import utils as langsmith_utils

    from app import CHAT_TRACE_MODES
    from app.llm_factory import resolve_model

    return {
        "app_version": "2.0.0",
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "llm_provider": settings.llm_provider,
        "aws_region": settings.aws_region if settings.llm_provider == "bedrock" else None,
        "llm_model": resolve_model(),
        "vertex_project_id": settings.vertex_project_id,
        "vertex_location": settings.vertex_location,
        "supabase_url": settings.supabase_url,
        "langsmith_tracing": str(langsmith_utils.tracing_is_enabled()).lower(),
        "langsmith_project": langsmith_utils.get_tracer_project(),
        "langsmith_chat_inputs": CHAT_TRACE_MODES["inputs"],
        "langsmith_chat_outputs": CHAT_TRACE_MODES["outputs"],
        "api_host": settings.api_host,
        "api_port": settings.api_port,
        "email_configured": os.path.exists(os.path.join(os.path.dirname(__file__), "..", "credentials.json")),
        "log_level": settings.log_level,
        "debug_mode": settings.debug_mode,
    }


def list_knowledge_base_docs() -> list[dict]:
    """List all knowledge base documents."""
    kb_path = settings.knowledge_base_path
    docs = []
    if kb_path.exists():
        for f in sorted(kb_path.iterdir()):
            if f.is_file() and f.suffix == ".md":
                stat = f.stat()
                docs.append({
                    "filename": f.name,
                    "size_bytes": stat.st_size,
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                })
    return docs


def get_knowledge_base_doc(filename: str) -> str | None:
    """Read a knowledge base document's content."""
    from pathlib import Path
    base_dir = settings.knowledge_base_path.resolve()
    doc_path = (base_dir / filename).resolve()
    try:
        doc_path.relative_to(base_dir)
    except ValueError:
        return None
    if doc_path.is_file() and doc_path.suffix == ".md":
        return doc_path.read_text(encoding="utf-8")
    return None
