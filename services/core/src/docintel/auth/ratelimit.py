"""Fixed-window counters in Postgres, so the limit holds across API replicas."""

import time

from sqlalchemy import text

from docintel.db.session import session_scope

PURGE_EVERY_S = 60
# Windows are at most a day long, so a row that started over 2 days ago ended over 1 day ago.
# ponytail: may keep short windows up to a day longer than needed; harmless, bounded.
_PURGE = (
    text("DELETE FROM rate_counters WHERE window_start < now() - interval '2 days'"),
    text("DELETE FROM sessions WHERE expires_at < now()"),
)
_last_purge = float("-inf")
_HIT = text(
    "INSERT INTO rate_counters (key, window_start, count) "
    "VALUES (:k, date_bin(make_interval(secs => :w), now(), timestamptz 'epoch'), 1) "
    "ON CONFLICT (key, window_start) DO UPDATE SET count = rate_counters.count + 1 "
    "RETURNING count"
)


async def hit(key: str, limit: int, window_s: int) -> bool:
    """Count one hit on `key`; False once the window holds more than `limit` hits."""
    async with session_scope() as s:
        count: int = (await s.execute(_HIT, {"k": key, "w": window_s})).scalar_one()
    await purge()
    return count <= limit


async def purge(*, force: bool = False) -> None:
    """Delete old rate windows and expired sessions, at most once a minute per process
    (called from the hit path)."""
    global _last_purge
    if not force and time.monotonic() - _last_purge < PURGE_EVERY_S:
        return
    _last_purge = time.monotonic()
    async with session_scope() as s:
        for statement in _PURGE:
            await s.execute(statement)


async def unhit(key: str, window_s: int) -> None:
    """Give back one hit, so only failures count (login: 5 *failed* attempts per window)."""
    async with session_scope() as s:
        await s.execute(
            text(
                "UPDATE rate_counters SET count = count - 1 WHERE key = :k AND window_start = "
                "date_bin(make_interval(secs => :w), now(), timestamptz 'epoch') AND count > 0"
            ),
            {"k": key, "w": window_s},
        )
