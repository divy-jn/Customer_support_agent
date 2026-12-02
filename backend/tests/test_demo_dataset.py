"""Acceptance cases for the retail seed and optional local HTTP login integration."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import os

import pytest

from scripts.generate_indian_dataset import generate_full_dataset

CLOCK = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)


def test_manifest_reproducible_and_balanced():
    data = generate_full_dataset(CLOCK)
    assert data == generate_full_dataset(CLOCK)
    assert [
        len(data[t])
        for t in ("customers", "products", "orders", "order_items", "payment_records", "tickets")
    ] == [8, 64, 32, 38, 32, 6]
    assert set(Counter(p["category"] for p in data["products"]).values()) == {16}
    assert len({p["sku"] for p in data["products"]}) == 64
    assert Counter(p["status"] for p in data["payment_records"]) == {
        "captured": 29,
        "pending": 1,
        "refunded": 2,
    }
    for order, payment in zip(data["orders"], data["payment_records"], strict=True):
        lines = [line for line in data["order_items"] if line["order_id"] == order["id"]]
        assert lines[0]["product_id"] == order["product_id"]
        assert sum(line["quantity"] * line["unit_price_inr"] for line in lines) == payment["amount"]
        assert order["id"] == payment["order_id"] and order["customer_id"] == payment["customer_id"]
        assert order["shipping_address"]["country"] == "IN"
    assert [p["order_id"] for p in data["payment_records"] if p["status"] == "pending"] == [19]
    assert [t["order_id"] for t in data["tickets"]] == [5, 7, 13, 16, 19, 25]
    assert bool(data["tickets"][-1]["closed_at"])


def test_real_demo_development_logins(monkeypatch):
    """Opt-in against the loopback PostgREST endpoint serving the seeded disposable DB."""
    port = os.getenv("TEST_DEMO_POSTGREST_PORT")
    if not port:
        pytest.skip("Local seeded PostgREST gateway not configured")
    import jwt
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from postgrest import SyncPostgrestClient
    from app import tools
    from app.config import settings
    from app.routes import router

    token = jwt.encode(
        {"role": "service_role", "exp": datetime.now(timezone.utc) + timedelta(minutes=3)},
        os.environ["TEST_DEMO_GATEWAY_SECRET"],
        algorithm="HS256",
    )
    gateway = SyncPostgrestClient(
        f"http://127.0.0.1:{int(port)}", headers={"Authorization": "Bearer " + token}
    )
    monkeypatch.setattr(tools, "supabase", gateway)
    monkeypatch.setattr(settings, "debug_mode", True)
    monkeypatch.setattr(settings, "app_environment", "test")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    with TestClient(app) as client, gateway:
        for owner, foreign in [(1, 2), (2, 1)]:
            login = client.post(
                "/api/v1/auth/dev-login", params={"email": f"demo{owner:02}@example.test"}
            )
            assert login.status_code == 200, login.text
            auth = {"Authorization": "Bearer " + login.json()["access_token"]}
            history = client.get(f"/api/v1/customers/{owner}/history", headers=auth)
            assert history.status_code == 200, history.text
            orders = history.json()["recent_orders"]
            assert orders and all(row["customer_id"] == owner for row in orders)
            assert (
                client.get(f"/api/v1/customers/{foreign}/history", headers=auth).status_code == 403
            )
