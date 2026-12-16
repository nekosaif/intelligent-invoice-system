"""FastAPI dependencies: who is calling, with which role, and whether a cookie request came
from our own origin. Deny by default: the AuthGate middleware authenticates every request
before routing and body parsing; only OPEN_PATHS skip it."""

from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from docintel.auth.sessions import API_KEY_RE, COOKIE, sha256
from docintel.db.models import ApiKey, AuthSession, User
from docintel.db.session import session_scope

Role = Literal["viewer", "reviewer", "admin"]
_RANK = {"viewer": 0, "reviewer": 1, "admin": 2}
# openapi.json is not open: it maps every route for an attacker (spec §14); signed-in callers
# get it, and `make gen-api` builds it from the code.
OPEN_PATHS = frozenset(
    {"/api/v1/auth/login", "/api/v1/auth/demo", "/api/v1/healthz", "/api/v1/readyz"}
)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class Me(BaseModel):
    id: UUID
    email: str
    role: Role


def role_allows(role: str, min_role: str) -> bool:
    return role in _RANK and min_role in _RANK and _RANK[role] >= _RANK[min_role]


def _origin_of(url: str) -> str:
    u = urlsplit(url)
    return f"{u.scheme}://{u.netloc}"


def origin_allowed(origin: str | None, referer: str | None, public_origin: str) -> bool:
    """Origin must equal PUBLIC_ORIGIN exactly (or one of its comma-separated origins); the
    Referer's origin stands in only when the Origin header is absent. Neither present: rejected."""
    if origin is None:
        if not referer:
            return False
        origin = _origin_of(referer)
    allowed = {o.strip().rstrip("/") for o in public_origin.split(",")} - {""}
    return origin in allowed


def client_ip(request: Request) -> str:
    """The socket peer, or the forwarded client when the peer is Caddy (ProxyHeadersMiddleware
    with FORWARDED_ALLOW_IPS rewrites request.client; nobody else's X-Forwarded-For counts)."""
    return request.client.host if request.client else "unknown"


def check_origin(request: Request) -> None:
    """403 for an unsafe method without our Origin. Applied to cookie-authenticated requests;
    bearer-key requests are exempt (a browser never attaches them by itself)."""
    if request.method in _SAFE_METHODS:
        return
    public_origin: str = request.app.state.settings.PUBLIC_ORIGIN
    if not origin_allowed(
        request.headers.get("origin"), request.headers.get("referer"), public_origin
    ):
        raise HTTPException(403, "forbidden")


async def _by_api_key(key: str) -> Me | None:
    if not API_KEY_RE.fullmatch(key):
        return None
    async with session_scope() as s:
        row = (
            await s.execute(
                select(ApiKey.id, User.id, User.email, User.role)
                .join(User, User.id == ApiKey.user_id)
                .where(
                    ApiKey.key_sha256 == sha256(key),
                    ApiKey.revoked_at.is_(None),
                    User.disabled_at.is_(None),
                )
            )
        ).one_or_none()
        if row is None:
            return None
        await s.execute(
            update(ApiKey)
            .where(
                ApiKey.id == row[0],
                or_(
                    ApiKey.last_used_at.is_(None),
                    ApiKey.last_used_at < func.now() - timedelta(minutes=1),
                ),
            )
            .values(last_used_at=func.now())
        )
    return Me(id=row[1], email=row[2], role=row[3])


async def _by_session(token: str) -> Me | None:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(User.id, User.email, User.role)
                .join(AuthSession, AuthSession.user_id == User.id)
                .where(
                    AuthSession.token_sha256 == sha256(token),
                    AuthSession.expires_at > func.now(),
                    User.disabled_at.is_(None),
                )
            )
        ).one_or_none()
    return None if row is None else Me(id=row[0], email=row[1], role=row[2])


async def current_user(request: Request) -> Me:
    """The caller, from `Authorization: Bearer dk_…` or the session cookie; 401 otherwise.
    A bearer header that fails never falls back to the cookie."""
    cached: Me | None = getattr(request.state, "user", None)
    if cached is not None:
        return cached
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        user = await _by_api_key(credential.strip())
    elif token := request.cookies.get(COOKIE):
        user = await _by_session(token)
        if user is not None:
            check_origin(request)
            request.state.session_token = token
    else:
        user = None
    if user is None:
        raise HTTPException(401, "unauthorized")
    request.state.user = user
    return user


OPEN_BODY_LIMIT = 4096  # bytes; the open POSTs are login and the demo (no body)


def _capped(receive: Receive, limit: int) -> Receive:
    """Wrap `receive` so a body (chunked or lying about its length) stops at `limit` bytes."""
    seen = 0

    async def wrapped() -> Message:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > limit:
                raise HTTPException(413, "too_large")
        return message

    return wrapped


class AuthGate:
    """ASGI middleware, deny by default. Outside OPEN_PATHS every HTTP request, whatever its
    method, needs a valid caller (401/403) before routing and before the body is read, so an
    anonymous request never gets an upload parsed. Open paths may send at most 4 KiB of
    body (413). Websockets are refused until a task needs them. The caller is cached on
    request.state for the route's own `current_user`/`require_role`."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await WebSocketClose(code=1008)(scope, receive, send)  # policy violation
            return
        if scope["type"] == "http":
            if scope["path"] in OPEN_PATHS:
                length = Headers(scope=scope).get("content-length", "0")
                if not length.isdigit() or int(length) > OPEN_BODY_LIMIT:
                    await JSONResponse({"code": "too_large"}, 413)(scope, receive, send)
                    return
                receive = _capped(receive, OPEN_BODY_LIMIT)
            else:
                try:
                    await current_user(Request(scope))
                except HTTPException as e:
                    await JSONResponse({"code": e.detail}, e.status_code)(scope, receive, send)
                    return
        await self.app(scope, receive, send)


class RequireRole:
    """Dependency: the caller, if their role is at least `min_role`; 403 otherwise. A class so
    tests can find it in every route's dependency tree (roles are never implied)."""

    def __init__(self, min_role: Role) -> None:
        self.min_role = min_role

    async def __call__(self, request: Request) -> Me:
        user = await current_user(request)
        if not role_allows(user.role, self.min_role):
            raise HTTPException(403, "forbidden")
        return user


def require_role(min_role: Role) -> RequireRole:
    return RequireRole(min_role)
