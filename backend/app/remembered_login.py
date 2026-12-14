"""Opt-in temporary browser sign-in for the two designated test identities."""

from base64 import urlsafe_b64encode
import hmac
import time
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field, SecretStr

from app.config import settings
from app.supabase_auth import verified_session

router = APIRouter()
Account = Literal["customer", "admin"]
EMAILS = {"customer": "customer@csa.divyjain.me", "admin": "admin@csa.divyjain.me"}


class TestSession(BaseModel):
    refresh_token: SecretStr | None = Field(default=None, min_length=1, max_length=1024)


def _cookie(account):
    return f"__Host-test-login-{account}"


def _cipher(account):
    key = hmac.digest(settings.jwt_secret.encode(), f"test-login-v1:{account}".encode(), "sha256")
    return Fernet(urlsafe_b64encode(key))


def _check_browser(request, action):
    # Require an explicit same-origin browser fetch. Never accept a link or form post.
    if action != "1" or request.headers.get("sec-fetch-site") != "same-origin":
        raise HTTPException(403, "Use the sign-in page on this site.")


@router.delete("/auth/test-login/{account}")
def forget(account: Account, request: Request, response: Response, x_test_login: str = Header("")):
    _check_browser(request, x_test_login)
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(_cookie(account), secure=True, httponly=True, samesite="strict")
    return {"forgotten": True}


@router.post("/auth/test-login/{account}")
def restore(account: Account, body: TestSession, request: Request, response: Response,
            x_test_login: str = Header("")):
    _check_browser(request, x_test_login)
    cipher = _cipher(account)
    lifetime = 8 * 60 * 60
    if body.refresh_token is not None:
        refresh = body.refresh_token.get_secret_value()
        issued = int(time.time())
    else:
        cookie = request.cookies.get(_cookie(account), "")
        try:
            refresh = cipher.decrypt(cookie.encode(), ttl=lifetime).decode()
            issued = cipher.extract_timestamp(cookie.encode())
        except InvalidToken as exc:
            raise HTTPException(401, "Sign in to remember this test account.") from exc

    if not settings.supabase_anon_key:
        raise HTTPException(503, "Test sign-in is not configured.")
    try:
        auth = httpx.post(
            f"{settings.supabase_url.rstrip('/')}/auth/v1/token",
            params={"grant_type": "refresh_token"}, headers={"apikey": settings.supabase_anon_key},
            json={"refresh_token": refresh}, timeout=6,
        )
        if auth.status_code in (400, 401, 403):
            raise HTTPException(401, "Sign in again to remember this account.")
        auth.raise_for_status()
        session = auth.json()
        token, rotated = session["access_token"], session["refresh_token"]
        if not all(isinstance(value, str) and value for value in (token, rotated)):
            raise ValueError()
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "Test sign-in temporarily unavailable.") from exc

    # Perform the full normal Supabase identity and current account/role checks every time.
    portal = "customer" if account == "customer" else "staff"
    result = verified_session(response, token, portal, expected_email=EMAILS[account])
    principal = result["principal"]
    if principal["role"] != account or principal["email"].lower() != EMAILS[account]:
        raise HTTPException(403, "This test account is unavailable.")

    # Keep the original expiry across refresh-token rotations. This cookie is never an app JWT.
    sealed = cipher.encrypt_at_time(rotated.encode(), current_time=issued).decode()
    response.set_cookie(_cookie(account), sealed, secure=True, httponly=True, samesite="strict",
                        expires=datetime.fromtimestamp(issued + lifetime, timezone.utc))
    return result
