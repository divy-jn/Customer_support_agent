"""Public sign-in for fixed, explicitly enabled project demo accounts."""

from typing import Literal

import httpx
from fastapi import APIRouter, Header, HTTPException, Request, Response

from app.config import settings
from app.supabase_auth import verified_session

router = APIRouter()
Account = Literal["customer", "agent", "admin"]
EMAILS = {
    "customer": "customer@csa.divyjain.me",
    "agent": "agent@csa.divyjain.me",
    "admin": "admin@csa.divyjain.me",
}


@router.post("/auth/test-login/{account}")
def demo_login(account: Account, request: Request, response: Response, x_test_login: str = Header("")):
    if x_test_login != "1" or request.headers.get("sec-fetch-site") != "same-origin":
        raise HTTPException(403, "Use the sign-in page on this site.")

    secret = {
        "customer": settings.demo_customer_password,
        "agent": settings.demo_agent_password,
        "admin": settings.demo_admin_password,
    }[account]
    password = secret.get_secret_value()
    if not password or not settings.supabase_anon_key:
        raise HTTPException(503, "Demo sign-in is not configured.")
    try:
        auth = httpx.post(
            f"{settings.supabase_url.rstrip('/')}/auth/v1/token",
            params={"grant_type": "password"}, headers={"apikey": settings.supabase_anon_key},
            json={"email": EMAILS[account], "password": password}, timeout=6,
        )
        auth.raise_for_status()
        token = auth.json()["access_token"]
        if not isinstance(token, str) or not token:
            raise ValueError()
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "Demo sign-in temporarily unavailable.") from exc

    portal = "customer" if account == "customer" else "staff"
    result = verified_session(response, token, portal, expected_email=EMAILS[account])
    # A linked customer profile may have a different contact email from its Supabase login.
    if result["principal"]["role"] != account:
        raise HTTPException(403, "This demo account is unavailable.")
    return result
