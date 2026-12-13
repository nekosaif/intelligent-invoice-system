"""Opaque session tokens and API keys. Only their SHA-256 is stored."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, func, insert

from docintel.config import get_settings
from docintel.db.models import AuthSession
from docintel.db.session import session_scope

COOKIE = "__Host-session"
SESSION_TTL = timedelta(hours=12)  # absolute, never extended
API_KEY_RE = re.compile(r"dk_[A-Za-z0-9_-]{43}")


def sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


MIN_SECRET_BYTES = 32


@lru_cache
def hmac_key(path: Path) -> bytes:
    """The session secret; refused when missing or shorter than 32 bytes (the error names
    the path, never the content)."""
    try:
        key = path.read_bytes().strip()
    except OSError:
        raise RuntimeError(f"session secret {path} is not readable") from None
    if len(key) < MIN_SECRET_BYTES:
        raise RuntimeError(f"session secret {path} is shorter than {MIN_SECRET_BYTES} bytes")
    return key


def keyed_hash(value: str) -> bytes:
    """HMAC-SHA256 under the session secret (ruling R38): rate-limit keys and failed-login
    audit rows identify an email or IP without holding it, and cannot be reversed by
    hashing a list of guesses."""
    return hmac.digest(hmac_key(get_settings().SESSION_SECRET_FILE), value.encode(), "sha256")


def session_cookie(token: str, *, clear: bool = False) -> str:
    """The Set-Cookie value. Built by hand: Starlette writes `SameSite=strict` in lower case.
    `__Host-` requires Secure, Path=/ and no Domain."""
    age = 0 if clear else int(SESSION_TTL.total_seconds())
    return f"{COOKIE}={token}; Max-Age={age}; Path=/; HttpOnly; Secure; SameSite=Strict"


async def create_session(user_id: UUID) -> str:
    """Store a new session for `user_id` and return its raw token (shown only to the client)."""
    token = secrets.token_urlsafe(32)
    async with session_scope() as s:
        await s.execute(
            insert(AuthSession).values(
                token_sha256=sha256(token), user_id=user_id, expires_at=func.now() + SESSION_TTL
            )
        )
    return token


async def delete_session(token: str) -> None:
    async with session_scope() as s:
        await s.execute(delete(AuthSession).where(AuthSession.token_sha256 == sha256(token)))


def new_api_key() -> str:
    return "dk_" + secrets.token_urlsafe(32)
