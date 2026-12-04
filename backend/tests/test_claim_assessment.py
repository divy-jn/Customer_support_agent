from datetime import datetime, timedelta, timezone

import pytest
from dateutil.relativedelta import relativedelta

from app.claim_assessment import _next_step

PURCHASE = datetime(2026, 8, 31, 8, tzinfo=timezone.utc)
DELIVERY = PURCHASE + timedelta(days=2)
JUST_AFTER = timedelta(microseconds=1)


def claim_facts(reported_at, *, issue="damaged_or_defective", category="audio_wearables"):
    return {
        "issue": issue,
        "completed_at": reported_at.isoformat(),
        "order_status": "delivered",
        "order_date": PURCHASE.isoformat(),
        "delivered_at": DELIVERY.isoformat(),
        "payment": {"status": "captured", "amount": "1499.00", "currency": "INR"},
        "basket_total": "1499.00",
        "lines": [{
            "quantity": 1, "purchased_quantity": 1, "unit_price_inr": "1499.00",
            "category": category, "warranty_months": 6 if category == "accessories" else 12,
            "accessory": None, "accessory_included": None,
        }],
    }


@pytest.mark.parametrize("offset, expected", [
    (timedelta(hours=48), "evidence_required"),
    (timedelta(hours=48) + JUST_AFTER, "specialist_review"),
])
def test_photo_deadline_uses_report_time_even_on_later_recheck(offset, expected):
    facts = claim_facts(DELIVERY + offset, issue="missing_contents")
    facts["lines"][0].update(accessory="Ear tips", accessory_included=True)
    assert _next_step(facts, DELIVERY + timedelta(days=7))[0] == expected


@pytest.mark.parametrize("category, days", [("audio_wearables", 15), ("accessories", 30)])
def test_return_deadline_uses_the_purchased_line_category(category, days):
    deadline = DELIVERY + timedelta(days=days)
    assert _next_step(claim_facts(deadline, category=category), deadline)[0] == "return_review"
    after = deadline + JUST_AFTER
    assert _next_step(claim_facts(after, category=category), after)[0] == "warranty_review"


def test_warranty_calendar_month_deadline_is_inclusive():
    deadline = PURCHASE + relativedelta(months=6)
    assert deadline == datetime(2027, 2, 28, 8, tzinfo=timezone.utc)
    assert _next_step(claim_facts(deadline, category="accessories"), deadline)[0] == "warranty_review"
    after = deadline + JUST_AFTER
    assert _next_step(claim_facts(after, category="accessories"), after)[0] == "specialist_review"


@pytest.mark.parametrize("missing", ["payment", "delivered_at"])
def test_missing_facts_require_specialist_review(missing):
    now = DELIVERY + timedelta(hours=6)
    facts = claim_facts(now)
    facts[missing] = None
    assert _next_step(facts, now)[0] == "specialist_review"


def test_pending_payment_is_checked_before_dates():
    now = DELIVERY + timedelta(hours=6)
    facts = claim_facts(now)
    facts["payment"]["status"] = "pending"
    facts["delivered_at"] = None
    route, message = _next_step(facts, now)
    assert route == "specialist_review" and "payment is still pending" in message


def test_inconsistent_payment_total_requires_verification():
    now = DELIVERY + timedelta(hours=6)
    facts = claim_facts(now)
    facts["payment"]["amount"] = "1498.99"
    route, message = _next_step(facts, now)
    assert route == "specialist_review" and "verify the payment" in message


@pytest.mark.parametrize(("issue", "order_status", "resolution", "message_fragment"), [
    ("delivery_dispute", "delivered", None, "investigate the recorded delivery"),
    ("delivery_dispute", "delivered", "investigation", "Delivery investigation requested"),
    ("delivery_dispute", "delivered", "customer_received", "This delivery claim is closed"),
    ("delivery_dispute", "shipped", None, "still in transit"),
    ("delivery_delay", "shipped", None, "still in transit"),
])
def test_delivery_investigation_never_requests_product_photos(issue, order_status, resolution, message_fragment):
    now = DELIVERY + timedelta(hours=6)
    facts = claim_facts(now, issue=issue)
    facts.update(lines=[], order_status=order_status, delivery_resolution=resolution, payment={"status": "pending"})
    route, message = _next_step(facts, now)
    assert route == "specialist_review" and message_fragment in message
    assert "photo" not in message
