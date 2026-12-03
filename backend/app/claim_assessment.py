"""Read-only eligibility guidance for an authenticated customer's completed claim."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from dateutil.relativedelta import relativedelta

from app.support_policy import SUPPORT_POLICY


def _utc(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(timezone.utc) if value else None


def _next_step(facts: dict, now: datetime) -> tuple[str, str]:
    payment = facts["payment"]
    if payment and payment["status"] == "pending":
        return "specialist_review", "Your payment is still pending. A specialist needs to review it before discussing a resolution."
    if (
        not payment or payment["status"] != "captured" or payment["currency"] != "INR"
        or facts["basket_total"] is None or Decimal(payment["amount"]) != Decimal(facts["basket_total"])
    ):
        return "specialist_review", "A specialist needs to verify the payment for this order before discussing a resolution."

    issue = facts["issue"]
    if issue in {"delivery_delay", "delivery_dispute"}:
        return "specialist_review", "Ask a specialist to investigate the delivery of this order."

    reported_at = _utc(facts["completed_at"])
    if reported_at is None:
        return "specialist_review", "A specialist needs to verify when this issue was reported."
    purchased_at, delivered_at = _utc(facts["order_date"]), _utc(facts["delivered_at"])
    if (
        facts["order_status"] != "delivered" or purchased_at is None or delivered_at is None
        or not purchased_at <= delivered_at <= reported_at <= now
    ):
        return "specialist_review", "A specialist needs to verify the purchase and delivery dates for this claim."

    lines = facts["lines"]
    if not lines or any(
        line["purchased_quantity"] is None or line["unit_price_inr"] is None
        or not 1 <= line["quantity"] <= line["purchased_quantity"]
        or (line["accessory"] is not None and not line["accessory_included"])
        for line in lines
    ):
        return "specialist_review", "A specialist needs to verify the affected items or box contents."

    photo_issue = {"damaged_or_defective": "delivery_damage"}.get(issue, issue)
    photo_deadline = delivered_at + timedelta(hours=SUPPORT_POLICY["photo_claim_hours_inclusive"])
    if photo_issue in SUPPORT_POLICY["photo_claim_types"] and reported_at <= photo_deadline:
        return "evidence_required", (
            "Please prepare photos of the affected product or model label and any packaging and contents you still have. "
            "You can use your order number as proof of purchase."
        )
    if issue == "damaged_or_defective":
        windows = SUPPORT_POLICY["return_days_inclusive"]
        if all(
            line["category"] in windows
            and reported_at <= delivered_at + timedelta(days=windows[line["category"]])
            for line in lines
        ):
            return "return_review", (
                "Ask support to check the return route for the affected items. "
                "An ordinary return requires the original condition and accessories."
            )
        if all(
            line["warranty_months"]
            and reported_at <= purchased_at + relativedelta(months=line["warranty_months"])
            for line in lines
        ):
            return "warranty_review", "Ask for warranty review if the issue is a manufacturing fault. Have the model and symptoms ready."
    return "specialist_review", "Ask a specialist to review the claim and confirm which options apply."


def assess_claim(customer_id: int, claim_id: UUID) -> dict | None:
    from app.tools import supabase

    facts = supabase.rpc("load_claim_assessment", {
        "p_customer_id": customer_id, "p_claim_id": str(claim_id),
    }).execute().data
    if facts is None:
        return None
    next_step, message = _next_step(facts, datetime.now(timezone.utc))
    return {
        "claim_id": str(claim_id),
        "policy_version": SUPPORT_POLICY["version"],
        "next_step": next_step,
        "message": message,
    }
