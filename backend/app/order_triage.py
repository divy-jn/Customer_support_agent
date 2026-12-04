"""Typed customer-chat boundary for the transactional order triage workflow."""

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.claim_assessment import assess_claim
from app.support_policy import SUPPORT_POLICY

PositiveId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
Quantity = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
OrderStatus = Literal["active", "shipped", "delivered", "cancelled", "refunded"]


def _pre_shipment_guidance(order: dict, now: datetime) -> str:
    cancellation = SUPPORT_POLICY["cancellation"]
    address_edit = SUPPORT_POLICY["address_edit"]
    minutes = SUPPORT_POLICY["address_edit_minutes_exclusive"]
    cutoff = datetime.fromisoformat(order["order_date"]) + timedelta(minutes=minutes)
    shipped = order["shipped_at"] is not None
    processing = order["processing_started_at"] is not None

    can_cancel = order["status"] == cancellation["order_status"] and (
        not cancellation["requires_unshipped"] or not shipped
    )
    can_edit = (
        order["status"] == address_edit["order_status"]
        and (not address_edit["requires_unshipped"] or not shipped)
        and (not address_edit["requires_unprocessed"] or not processing)
        and now < cutoff
    )
    cancellation_help = (
        "You can ask in chat for help cancelling this order." if can_cancel
        else "Cancellation help is available for active orders that have yet to ship."
    )
    if can_edit:
        return f"{cancellation_help} Contact support promptly to request a change to this order's delivery address."

    address_help = f"Delivery address changes are available for less than {minutes} minutes after purchase, before processing or shipment."
    if now >= cutoff:
        address_help = f"The delivery address change window has closed. {address_help}"
    elif processing:
        address_help = f"Processing has already started. {address_help}"
    return f"{cancellation_help} {address_help} Contact support if you need help with delivery."


class TriageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Open(TriageInput):
    kind: Literal["open"]


class SelectOrder(TriageInput):
    kind: Literal["select_order"]
    order_id: PositiveId
    order_status: OrderStatus


class SelectIssue(TriageInput):
    kind: Literal["select_issue"]
    issue: Literal[
        "order_status", "pre_shipment_help", "tracking", "delivery_delay",
        "wrong_item", "damaged_or_defective", "missing_contents", "delivery_dispute",
    ]


class AffectedLine(TriageInput):
    line_id: PositiveId
    quantity: Quantity


class SelectLines(TriageInput):
    kind: Literal["select_lines"]
    lines: list[AffectedLine] = Field(min_length=1)


class MissingContents(TriageInput):
    line_id: PositiveId
    accessory: Annotated[str, Field(min_length=1)] | None


class SelectAccessories(TriageInput):
    kind: Literal["select_accessories"]
    lines: list[MissingContents] = Field(min_length=1)


class AssessClaim(TriageInput):
    kind: Literal["assess_claim"]
    claim_id: UUID


class ResolveDeliveryDispute(TriageInput):
    kind: Literal["resolve_delivery_dispute"]
    claim_id: UUID
    outcome: Literal["investigation", "customer_received"]


class TriageRequest(TriageInput):
    type: Literal["order_triage"]
    client_request_id: UUID
    revision: Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
    action: Open | SelectOrder | SelectIssue | SelectLines | SelectAccessories | AssessClaim | ResolveDeliveryDispute = Field(
        discriminator="kind",
    )


def order_triage(customer_id: int, session_id: str, request: TriageRequest | None = None) -> dict:
    """One database call provides validation, transition, and a customer-safe projection."""
    from app.tools import supabase

    result = supabase.rpc("order_triage", {
        "p_customer_id": customer_id,
        "p_session_id": session_id,
        "p_request_id": str(request.client_request_id) if request else None,
        "p_revision": request.revision if request else None,
        "p_action": request.action.model_dump(mode="json") if request else None,
    }).execute().data
    if isinstance(result, dict) and (order := result.pop("pre_shipment", None)) is not None:
        result["message"] = _pre_shipment_guidance(order, datetime.now(timezone.utc))
    return result


def handle_triage_action(customer_id: int | None, session_id: str, data: dict) -> dict:
    if customer_id is None:
        return {"status": "not_found", "message": "Sign in to use order help."}
    try:
        request = TriageRequest.model_validate(data)
    except ValidationError:
        return {"status": "invalid", "message": "Invalid order help selection. Check the quantities and choices."}
    if isinstance(request.action, AssessClaim):
        assessment = assess_claim(customer_id, request.action.claim_id)
        if assessment is None:
            return {"status": "not_found", "message": "This completed claim is unavailable.", "assessment": None}
        return {"status": "ok", "message": None, "assessment": assessment}
    return order_triage(customer_id, session_id, request)
