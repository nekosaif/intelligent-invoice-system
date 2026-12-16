"""/api/v1/auth: login, logout, me (contracts §1), and the open demo (DEMO_VIEWER_EMAIL)."""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from docintel.auth.audit import audit
from docintel.auth.deps import Me, client_ip, current_user, origin_allowed
from docintel.auth.passwords import dummy_hash, verify_password
from docintel.auth.ratelimit import hit, unhit
from docintel.auth.sessions import create_session, delete_session, keyed_hash, session_cookie
from docintel.db.models import User
from docintel.db.session import session_scope

LOGIN_LIMIT, LOGIN_WINDOW_S = 5, 60
# Per client address, checked before the user lookup: fresh emails dodge the per-email limit,
# and every failure for an unknown email would otherwise write an audit row (A8).
# ponytail: one office behind one NAT shares it; only failures count (a success gives back).
LOGIN_IP_LIMIT = 30
# Demo sign-ins per client address a minute: each makes a session row. Its own key, so a spent
# password lockout never blocks the demo, and the demo never spends a login slot.
DEMO_IP_LIMIT = 30
# Argon2 takes 64 MiB per verification: cap concurrent ones so a login flood (fresh emails
# dodge the per-email limit) cannot exhaust memory.
_ARGON2_SLOTS = asyncio.Semaphore(4)

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


async def _find_user(email: str) -> User | None:
    """By email, case-insensitively (`email` already lower-cased)."""
    async with session_scope() as s:
        return (
            await s.execute(
                # exact match first: the unique constraint is case-sensitive
                select(User)
                .where(func.lower(User.email) == email)
                .order_by(User.email != email)
                .limit(1)
            )
        ).scalar_one_or_none()


def _check_login_origin(request: Request) -> None:
    # Login carries no cookie, but a browser always sends Origin on a cross-site POST:
    # refuse a foreign one (login CSRF). Non-browser clients send none.
    origin = request.headers.get("origin")
    if origin is not None and not origin_allowed(
        origin, None, request.app.state.settings.PUBLIC_ORIGIN
    ):
        raise HTTPException(403, "forbidden")


def _demo_email(request: Request) -> str:
    email: str = request.app.state.settings.DEMO_VIEWER_EMAIL
    return email.strip().lower()


def _email_id(email: str) -> UUID:
    """Failed logins are audited by a keyed hash of the email (first 128 bits, since
    audit_log.object_id is a uuid), never the email itself."""
    return UUID(bytes=keyed_hash(email)[:16])


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response) -> Me:
    _check_login_origin(request)
    ip, email = client_ip(request), body.email.strip().lower()
    # Each attempt takes a slot before the password is checked (atomic, so concurrent guesses
    # cannot overrun the limit, and a correct guess after 5 failures still gets 429); a
    # success gives its slot back, so only failures count (Task 4 brief; spec §14 is looser).
    ip_key = "login-ip:" + keyed_hash(ip).hex()
    if not await hit(ip_key, LOGIN_IP_LIMIT, LOGIN_WINDOW_S):
        raise HTTPException(429, "rate_limited")
    key = "login:" + keyed_hash(f"{ip}|{email}").hex()  # R38: no raw IP or email at rest
    if not await hit(key, LOGIN_LIMIT, LOGIN_WINDOW_S):
        raise HTTPException(429, "rate_limited")
    user = await _find_user(email)
    pw_hash = user.password_hash if user is not None and user.disabled_at is None else None
    if email == _demo_email(request):
        pw_hash = None  # the open demo user has no password login, so no lockout to provoke
    # Always one Argon2 verification, so unknown, disabled and wrong all take the same time.
    async with _ARGON2_SLOTS:
        ok = await asyncio.to_thread(verify_password, body.password, pw_hash or dummy_hash())
    if user is None or pw_hash is None or not ok:
        # R38: no raw identifiers of a failed attempt at rest, so no IP either.
        await audit(user.id if user else None, "login_failed", "email_hmac", _email_id(email), None)
        raise HTTPException(401, "invalid_credentials")
    await unhit(key, LOGIN_WINDOW_S)
    await unhit(ip_key, LOGIN_WINDOW_S)
    token = await create_session(user.id)
    await audit(user.id, "login_succeeded", None, None, ip)
    response.headers.append("set-cookie", session_cookie(token))
    return Me(id=user.id, email=user.email, role=user.role)


@router.get("/demo", status_code=204)
async def demo_available(request: Request) -> Response:
    """204 when the open demo is on, 404 when off: the web asks before showing the demo note."""
    if not _demo_email(request):
        raise HTTPException(404, "not_found")
    return Response(status_code=204)


@router.post("/demo")
async def demo_login(request: Request, response: Response) -> Me:
    """A session for DEMO_VIEWER_EMAIL, no password: 404 when off, 403 unless that user is an
    enabled viewer. Same Origin check as login, and a per-IP limit of its own."""
    email = _demo_email(request)
    if not email:
        raise HTTPException(404, "not_found")
    _check_login_origin(request)
    ip = client_ip(request)
    if not await hit("demo-ip:" + keyed_hash(ip).hex(), DEMO_IP_LIMIT, LOGIN_WINDOW_S):
        raise HTTPException(429, "rate_limited")
    user = await _find_user(email)
    if user is None or user.disabled_at is not None or user.role != "viewer":
        raise HTTPException(403, "forbidden")
    token = await create_session(user.id)
    await audit(user.id, "login_succeeded", None, None, ip)
    response.headers.append("set-cookie", session_cookie(token))
    return Me(id=user.id, email=user.email, role="viewer")


@router.post("/logout", status_code=204)
async def logout(request: Request, user: Annotated[Me, Depends(current_user)]) -> Response:
    token: str | None = getattr(request.state, "session_token", None)
    if token is not None:
        await delete_session(token)
    await audit(user.id, "logout", None, None, client_ip(request))
    response = Response(status_code=204)
    response.headers.append("set-cookie", session_cookie("", clear=True))
    return response


@router.get("/me")
async def me(user: Annotated[Me, Depends(current_user)]) -> Me:
    return user
