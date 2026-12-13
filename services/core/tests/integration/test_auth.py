"""Auth against the real schema (make up-test). The app commits, so every test uses its own
user (unique email) and cleans it up; rate counters are keyed by that email."""

import asyncio
import hashlib
import os
import re
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import Connection, text

from docintel import cli
from docintel.api import auth as auth_api
from docintel.api.app import create_app
from docintel.auth.deps import OPEN_PATHS, Me, RequireRole, require_role, role_allows
from docintel.auth.passwords import hash_password
from docintel.auth.ratelimit import purge
from docintel.auth.sessions import keyed_hash
from docintel.config import get_settings
from docintel.db.session import get_sessionmaker

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[4]
S3_PORT = os.environ.get("DOCINTEL_TEST_S3_PORT", "58333")  # as conftest.py / compose.test.yaml

PASSWORD = "pw-correct-1"  # noqa: S105 (test fixture)
ORIGIN = {"Origin": "https://localhost:8443"}
_HASH = hash_password(PASSWORD)  # once: Argon2 is deliberately slow


@dataclass
class AUser:
    id: UUID
    email: str


def _clear_caches() -> None:
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()


@pytest.fixture
def app(
    app_url: str, migrated: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[FastAPI]:
    monkeypatch.setenv("DATABASE_URL", app_url)
    monkeypatch.setenv("S3_ENDPOINT", f"http://127.0.0.1:{S3_PORT}")
    secret = tmp_path / "session_secret"
    secret.write_text(secrets.token_urlsafe(48))
    monkeypatch.setenv("SESSION_SECRET_FILE", str(secret))
    _clear_caches()
    yield create_app()
    _clear_caches()


def _client(app: FastAPI, peer: str = "127.0.0.1") -> TestClient:
    # https: the Secure cookie is only sent back over https.
    return TestClient(app, base_url="https://testserver", client=(peer, 50000))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with _client(app) as c:
        yield c


def _make_user(conn: Connection, role: str) -> AUser:
    email = f"u-{uuid4().hex[:12]}@example.test"
    uid = conn.execute(
        text("INSERT INTO users (email, password_hash, role) VALUES (:e, :h, :r) RETURNING id"),
        {"e": email, "h": _HASH, "r": role},
    ).scalar_one()
    return AUser(uid, email)


@pytest.fixture
def make_user(app_conn: Connection) -> Iterator[Callable[[str], AUser]]:
    made: list[UUID] = []

    def make(role: str) -> AUser:
        u = _make_user(app_conn, role)
        made.append(u.id)
        return u

    yield make
    for uid in made:  # sessions and api_keys cascade
        app_conn.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid})


@pytest.fixture
def user(make_user: Callable[[str], AUser]) -> AUser:
    return make_user("viewer")


@pytest.fixture
def reviewer(make_user: Callable[[str], AUser]) -> AUser:
    return make_user("reviewer")


def _login(c: TestClient, u: AUser) -> None:
    r = c.post("/api/v1/auth/login", json={"email": u.email, "password": PASSWORD})
    assert r.status_code == 200, r.text


@pytest.fixture
def reviewer_client_no_origin(app: FastAPI, reviewer: AUser) -> Iterator[TestClient]:
    with _client(app) as c:
        _login(c, reviewer)
        yield c


@pytest.fixture
def api_key(user: AUser, app_conn: Connection) -> str:
    key = "dk_" + "A" * 11 + uuid4().hex  # 43 chars after the prefix
    app_conn.execute(
        text("INSERT INTO api_keys (key_sha256, user_id, name) VALUES (:h, :u, 'test')"),
        {"h": hashlib.sha256(key.encode()).hexdigest(), "u": user.id},
    )
    return key


# --- the brief's tests ---------------------------------------------------------------------


def test_login_sets_hardened_cookie(client: TestClient, user: AUser) -> None:
    r = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    c = r.headers["set-cookie"]
    assert r.status_code == 200 and c.startswith("__Host-session=")
    assert all(f in c for f in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"))
    assert "domain" not in c.lower()
    assert r.json() == {"id": str(user.id), "email": user.email, "role": "viewer"}


def test_sixth_bad_login_in_a_minute_is_429(client: TestClient, user: AUser) -> None:
    codes = [
        client.post("/api/v1/auth/login", json={"email": user.email, "password": "x"}).status_code
        for _ in range(6)
    ]
    assert codes == [401] * 5 + [429]


def test_role_order() -> None:
    assert [role_allows(r, "reviewer") for r in ("viewer", "reviewer", "admin")] == [
        False,
        True,
        True,
    ]


def test_cookie_post_without_origin_is_403(reviewer_client_no_origin: TestClient) -> None:
    assert reviewer_client_no_origin.post("/api/v1/auth/logout").status_code == 403


def test_api_key_authenticates(client: TestClient, api_key: str) -> None:
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {api_key}"}).status_code
        == 200
    )


# Routes the walks below must find; a discovery break then fails loudly instead of passing
# with nothing checked. Extend as tasks add routes.
KNOWN_ROUTES = {
    "/api/v1/auth/me",
    "/api/v1/auth/logout",
    "/api/v1/files",
    "/api/v1/files/{file_id}",
    "/api/v1/invoices",
    "/api/v1/search",
}


def api_routes(app: FastAPI) -> list[RouteContext]:
    """Every APIRoute of the app with its effective path and dependency tree, including
    routes in included routers (FastAPI 0.168 keeps those behind one _IncludedRouter entry
    in app.routes, so walking app.routes alone sees none of them)."""
    found = [
        rc for rc in iter_route_contexts(app.routes) if isinstance(rc.original_route, APIRoute)
    ]
    assert {rc.path for rc in found} >= KNOWN_ROUTES, "route discovery is broken"
    return found


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", lambda m: "1" if m[0] == "{n}" else str(uuid4()), path)


def test_every_route_requires_auth(client: TestClient, app: FastAPI) -> None:
    checked = 0
    for route in api_routes(app):
        path = route.path or ""
        if path.startswith("/api/v1") and path not in OPEN_PATHS:
            for method in route.methods or ():
                r = client.request(method, _fill(path))
                assert r.status_code in (401, 403), (method, path)
                checked += 1
    assert checked >= len(KNOWN_ROUTES)


# --- login ------------------------------------------------------------------------------------


def test_unknown_email_and_wrong_password_look_the_same(client: TestClient, user: AUser) -> None:
    wrong = client.post("/api/v1/auth/login", json={"email": user.email, "password": "nope"})
    unknown = client.post(
        "/api/v1/auth/login", json={"email": f"x{user.email}", "password": PASSWORD}
    )
    assert (wrong.status_code, wrong.content) == (unknown.status_code, unknown.content)
    assert wrong.json() == {"code": "invalid_credentials"}


def test_rate_limited_body(client: TestClient, user: AUser) -> None:
    for _ in range(5):
        client.post("/api/v1/auth/login", json={"email": user.email, "password": "x"})
    r = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert (r.status_code, r.json()) == (429, {"code": "rate_limited"})  # even the right password


def test_login_email_is_case_insensitive(client: TestClient, user: AUser) -> None:
    r = client.post("/api/v1/auth/login", json={"email": user.email.upper(), "password": PASSWORD})
    assert r.status_code == 200


def test_login_from_foreign_origin_is_403(client: TestClient, user: AUser) -> None:
    r = client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": PASSWORD},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    r = client.post("/api/v1/auth/login", json={"email": 5, "password": "s3cret-sentinel"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_request"
    assert "s3cret-sentinel" not in r.text


# --- sessions ---------------------------------------------------------------------------------


def test_session_cookie_authenticates_me(client: TestClient, user: AUser) -> None:
    _login(client, user)
    assert client.get("/api/v1/auth/me").json()["email"] == user.email


def test_token_stored_only_as_sha256(client: TestClient, user: AUser, app_conn: Connection) -> None:
    _login(client, user)
    token = client.cookies["__Host-session"]
    stored = app_conn.execute(
        text("SELECT token_sha256, expires_at - created_at FROM sessions WHERE user_id = :u"),
        {"u": user.id},
    ).one()
    assert stored[0] == hashlib.sha256(token.encode()).hexdigest()
    assert stored[1].total_seconds() == pytest.approx(12 * 3600, abs=5)


def test_logout_deletes_the_session(client: TestClient, user: AUser, app_conn: Connection) -> None:
    _login(client, user)
    token = client.cookies["__Host-session"]
    r = client.post("/api/v1/auth/logout", headers=ORIGIN)
    assert r.status_code == 204
    assert "Max-Age=0" in r.headers["set-cookie"]
    n = app_conn.execute(text("SELECT count(*) FROM sessions WHERE user_id = :u"), {"u": user.id})
    assert n.scalar_one() == 0
    client.cookies.set("__Host-session", token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_cookie_post_with_foreign_origin_is_403(client: TestClient, user: AUser) -> None:
    _login(client, user)
    r = client.post("/api/v1/auth/logout", headers={"Origin": "https://localhost:8443.evil"})
    assert r.status_code == 403


def test_cookie_post_with_referer_fallback(client: TestClient, user: AUser) -> None:
    _login(client, user)
    r = client.post("/api/v1/auth/logout", headers={"Referer": "https://localhost:8443/files"})
    assert r.status_code == 204


def test_expired_session_is_rejected(
    client: TestClient, user: AUser, owner_conn: Connection
) -> None:
    _login(client, user)
    owner_conn.execute(
        text("UPDATE sessions SET expires_at = now() - interval '1 second' WHERE user_id = :u"),
        {"u": user.id},
    )
    assert client.get("/api/v1/auth/me").status_code == 401


def test_disabled_user_cannot_log_in_and_loses_sessions(
    client: TestClient, user: AUser, app_conn: Connection
) -> None:
    _login(client, user)
    app_conn.execute(text("UPDATE users SET disabled_at = now() WHERE id = :u"), {"u": user.id})
    assert client.get("/api/v1/auth/me").status_code == 401
    r = client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert (r.status_code, r.json()) == (401, {"code": "invalid_credentials"})


def test_unauthenticated_body(client: TestClient) -> None:
    r = client.get("/api/v1/auth/me")
    assert (r.status_code, r.json()) == (401, {"code": "unauthorized"})


# --- API keys ---------------------------------------------------------------------------------


def test_bearer_post_is_exempt_from_origin(client: TestClient, api_key: str) -> None:
    r = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {api_key}"})
    assert r.status_code == 204


def test_bad_bearer_does_not_fall_back_to_cookie(client: TestClient, user: AUser) -> None:
    _login(client, user)
    r = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer dk_wrong"})
    assert r.status_code == 401


def test_revoked_api_key_is_rejected(
    client: TestClient, user: AUser, api_key: str, app_conn: Connection
) -> None:
    app_conn.execute(
        text("UPDATE api_keys SET revoked_at = now() WHERE user_id = :u"), {"u": user.id}
    )
    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {api_key}"})
    assert r.status_code == 401


def test_api_key_last_used_at_updates_at_most_once_a_minute(
    client: TestClient, api_key: str, app_conn: Connection
) -> None:
    h = hashlib.sha256(api_key.encode()).hexdigest()
    q = text("SELECT last_used_at FROM api_keys WHERE key_sha256 = :h")
    auth = {"Authorization": f"Bearer {api_key}"}
    client.get("/api/v1/auth/me", headers=auth)
    first = app_conn.execute(q, {"h": h}).scalar_one()
    client.get("/api/v1/auth/me", headers=auth)
    assert first is not None and app_conn.execute(q, {"h": h}).scalar_one() == first


def test_disabled_users_api_key_is_rejected(
    client: TestClient, user: AUser, api_key: str, app_conn: Connection
) -> None:
    app_conn.execute(text("UPDATE users SET disabled_at = now() WHERE id = :u"), {"u": user.id})
    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {api_key}"})
    assert r.status_code == 401


# --- roles, docs, audit, client IP -----------------------------------------------------------


def test_require_role_forbids_lower_roles(app: FastAPI, make_user: Callable[[str], AUser]) -> None:
    @app.get("/api/v1/_admin_only")
    def admin_only(u: Me = Depends(require_role("admin"))) -> dict[str, str]:  # noqa: B008
        return {"ok": u.role}

    for role, expected in (("reviewer", 403), ("admin", 200)):
        with _client(app) as c:
            _login(c, make_user(role))
            r = c.get("/api/v1/_admin_only")
            assert r.status_code == expected
    assert r.json() == {"ok": "admin"}


def test_only_openapi_json_is_served(client: TestClient, user: AUser) -> None:
    assert client.get("/api/v1/openapi.json").status_code == 401  # signed-in callers only
    _login(client, user)
    assert client.get("/api/v1/openapi.json").status_code == 200
    for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/docs"):
        assert client.get(path).status_code == 404


def _audit(conn: Connection, user_id: UUID) -> list[tuple[str, str | None]]:
    rows = conn.execute(
        text("SELECT action, host(ip) FROM audit_log WHERE user_id = :u ORDER BY at, id"),
        {"u": user_id},
    )
    return [(r[0], r[1]) for r in rows]


def test_audit_records_ids_only(client: TestClient, user: AUser, app_conn: Connection) -> None:
    client.post("/api/v1/auth/login", json={"email": user.email, "password": "wrong-pw"})
    _login(client, user)
    client.post("/api/v1/auth/logout", headers=ORIGIN)
    assert _audit(app_conn, user.id) == [
        ("login_failed", None),  # R38: no IP for a failed attempt
        ("login_succeeded", "127.0.0.1"),
        ("logout", "127.0.0.1"),
    ]
    digest = keyed_hash(user.email)
    row = app_conn.execute(
        text(
            "SELECT object_type, object_id FROM audit_log WHERE action = 'login_failed' "
            "AND user_id = :u"
        ),
        {"u": user.id},
    ).one()
    assert (row[0], row[1]) == ("email_hmac", UUID(bytes=digest[:16]))


def test_failed_login_for_unknown_email_is_audited_by_hash(
    client: TestClient, app_conn: Connection
) -> None:
    email = f"ghost-{uuid4().hex}@example.test"
    client.post("/api/v1/auth/login", json={"email": email, "password": "whatever-1"})
    oid = UUID(bytes=keyed_hash(email)[:16])
    n = app_conn.execute(
        text(
            "SELECT count(*) FROM audit_log WHERE action = 'login_failed' AND object_id = :o "
            "AND user_id IS NULL"
        ),
        {"o": oid},
    )
    assert n.scalar_one() == 1


@pytest.mark.parametrize(
    ("peer", "expected"),
    [("10.231.10.2", "203.0.113.5"), ("198.51.100.7", "198.51.100.7")],
)
def test_forwarded_for_is_trusted_only_from_caddy(
    app: FastAPI, user: AUser, app_conn: Connection, peer: str, expected: str
) -> None:
    with _client(app, peer) as c:
        c.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": PASSWORD},
            headers={"X-Forwarded-For": "203.0.113.5"},
        )
    assert _audit(app_conn, user.id) == [("login_succeeded", expected)]


def test_cli_create_user_then_login(
    app: FastAPI, app_conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = f"cli-{uuid4().hex[:12]}@example.test"
    monkeypatch.setattr(cli, "getpass", lambda _: "a-long-password")
    try:
        cli.main(["create-user", "--email", email.upper(), "--role", "reviewer"])
        with _client(app) as c:
            r = c.post("/api/v1/auth/login", json={"email": email, "password": "a-long-password"})
            assert r.json()["role"] == "reviewer"
        cli.main(["create-api-key", "--email", email, "--name", "t"])
    finally:
        app_conn.execute(text("DELETE FROM users WHERE email = :e"), {"e": email})


def test_a_route_without_auth_dependencies_is_still_closed(
    app: FastAPI, client: TestClient
) -> None:
    @app.get("/api/v1/_forgot_auth")
    def forgot() -> dict[str, str]:
        return {}

    assert client.get("/api/v1/_forgot_auth").status_code == 401


def test_successful_logins_do_not_count_toward_the_limit(client: TestClient, user: AUser) -> None:
    codes = [
        client.post("/api/v1/auth/login", json={"email": user.email, "password": pw}).status_code
        for pw in [PASSWORD] * 6 + ["x"] * 5 + ["x"]
    ]
    assert codes == [200] * 6 + [401] * 5 + [429]


class _Body(BaseModel):
    x: int


def test_anonymous_body_is_rejected_before_parsing(app: FastAPI, client: TestClient) -> None:
    @app.post("/api/v1/_with_body")
    def with_body(b: _Body) -> dict[str, str]:
        return {}

    r = client.post(
        "/api/v1/_with_body", content=b"{", headers={"content-type": "application/json"}
    )
    assert (r.status_code, r.json()) == (401, {"code": "unauthorized"})


def test_failed_login_leaves_no_raw_email_or_ip_at_rest(
    app: FastAPI, user: AUser, app_conn: Connection
) -> None:
    peer = "198.51.100.23"
    with _client(app, peer) as c:
        r = c.post("/api/v1/auth/login", json={"email": user.email, "password": "wrong-pw"})
        assert r.status_code == 401
    key = "login:" + keyed_hash(f"{peer}|{user.email}").hex()
    assert (
        app_conn.execute(
            text("SELECT count FROM rate_counters WHERE key = :k"), {"k": key}
        ).scalar_one()
        == 1
    )
    # Scoped to this test's own email and peer (the test DB is shared).
    leaks = app_conn.execute(
        text(
            "SELECT (SELECT count(*) FROM rate_counters t WHERE strpos(t::text, :e) > 0 "
            "OR (t.key = :k AND strpos(t::text, :p) > 0)) + (SELECT count(*) FROM audit_log t "
            "WHERE strpos(t::text, :e) > 0 OR (t.user_id = :u AND strpos(t::text, :p) > 0))"
        ),
        {"e": user.email, "p": peer, "u": user.id, "k": key},
    )
    assert leaks.scalar_one() == 0


def test_purge_removes_old_windows(app: FastAPI, app_conn: Connection) -> None:
    old, new = f"test-old-{uuid4().hex}", f"test-new-{uuid4().hex}"
    app_conn.execute(
        text(
            "INSERT INTO rate_counters (key, window_start, count) VALUES "
            "(:o, now() - interval '3 days', 1), (:n, now() - interval '1 hour', 1)"
        ),
        {"o": old, "n": new},
    )

    async def run() -> None:
        await purge(force=True)
        await get_sessionmaker().kw["bind"].dispose()

    asyncio.run(run())
    left = app_conn.execute(
        text("SELECT key FROM rate_counters WHERE key IN (:o, :n)"), {"o": old, "n": new}
    ).scalars()
    assert list(left) == [new]
    app_conn.execute(text("DELETE FROM rate_counters WHERE key = :n"), {"n": new})


def test_anonymous_options_route_is_401(app: FastAPI, client: TestClient) -> None:
    @app.options("/api/v1/_opt")
    def opt() -> dict[str, str]:
        return {"secret": "data"}

    assert client.options("/api/v1/_opt").status_code == 401
    assert client.options("/api/v1/auth/me").status_code == 401


def test_websockets_are_refused(app: FastAPI, client: TestClient, user: AUser) -> None:
    @app.websocket("/api/v1/_ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text("hello")

    _login(client, user)  # refused even with a session: no task needs websockets yet
    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/api/v1/_ws"):
        pass
    assert e.value.code == 1008


def test_open_path_rejects_large_declared_body(client: TestClient) -> None:
    r = client.post(
        "/api/v1/auth/login",
        content=b"{" + b" " * 5000 + b"}",
        headers={"content-type": "application/json"},
    )
    assert (r.status_code, r.json()) == (413, {"code": "too_large"})


def test_open_path_caps_chunked_body(client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"email": "a@b.c", "password": "'
        for _ in range(10):
            yield b"x" * 1000
        yield b'"}'

    r = client.post(
        "/api/v1/auth/login", content=chunks(), headers={"content-type": "application/json"}
    )
    assert "content-length" not in r.request.headers
    assert (r.status_code, r.json()) == (413, {"code": "too_large"})


def _has_role_check(dependant: Dependant) -> bool:
    return isinstance(dependant.call, RequireRole) or any(
        _has_role_check(d) for d in dependant.dependencies
    )


def _routes_without_role(app: FastAPI) -> list[str]:
    no_role = OPEN_PATHS | {"/api/v1/auth/me", "/api/v1/auth/logout"}
    return [
        f"{sorted(r.methods or ())} {r.path}"
        for r in api_routes(app)
        if r.path not in no_role and not _has_role_check(r.dependant)
    ]


def test_every_route_checks_a_role(app: FastAPI) -> None:
    """Roles are never implied by being signed in: each route names its minimum role."""
    assert _routes_without_role(app) == []


def test_role_check_detection_works(app: FastAPI) -> None:
    @app.get("/api/v1/_viewer")
    def viewer(u: Me = Depends(require_role("viewer"))) -> dict[str, str]:  # noqa: B008
        return {}

    @app.get("/api/v1/_no_role")
    def no_role() -> dict[str, str]:
        return {}

    nested = APIRouter(prefix="/_nested")
    guarded = APIRouter(prefix="/_guarded", dependencies=[Depends(require_role("admin"))])

    @nested.get("/open")
    def nested_open() -> dict[str, str]:
        return {}

    @guarded.get("/x")
    def guarded_x() -> dict[str, str]:
        return {}

    outer = APIRouter(prefix="/api/v1")
    outer.include_router(nested)
    outer.include_router(guarded)
    app.include_router(outer)

    assert set(_routes_without_role(app)) == {
        "['GET'] /api/v1/_no_role",
        "['GET'] /api/v1/_nested/open",
    }


def test_expired_sessions_are_purged(user: AUser, app: FastAPI, app_conn: Connection) -> None:
    app_conn.execute(
        text(
            "INSERT INTO sessions (token_sha256, user_id, expires_at) "
            "VALUES (:t, :u, now() - interval '1 second')"
        ),
        {"t": uuid4().hex, "u": user.id},
    )

    async def run() -> None:
        await purge(force=True)
        await get_sessionmaker().kw["bind"].dispose()

    asyncio.run(run())
    n = app_conn.execute(text("SELECT count(*) FROM sessions WHERE user_id = :u"), {"u": user.id})
    assert n.scalar_one() == 0


def test_cli_refuses_existing_user(
    app: FastAPI, user: AUser, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "getpass", lambda _: "a-long-password")
    with pytest.raises(SystemExit, match=r"^refused: user exists$"):
        cli.main(["create-user", "--email", user.email, "--role", "viewer"])
    out = capsys.readouterr()
    assert "argon2" not in out.out + out.err


def test_per_ip_login_cap_runs_before_the_lookup(
    client: TestClient, app_conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A8: fresh emails dodge the per-email limit; the per-IP cap stops them before the user
    lookup, so attempts past it leave no audit row."""
    monkeypatch.setattr(auth_api, "LOGIN_IP_LIMIT", 3)
    emails = [f"spray-{uuid4().hex}@example.test" for _ in range(5)]
    got = [
        client.post("/api/v1/auth/login", json={"email": e, "password": "x"}).status_code
        for e in emails
    ]
    assert got == [401, 401, 401, 429, 429]
    audited = [
        app_conn.execute(
            text("SELECT count(*) FROM audit_log WHERE action = 'login_failed' AND object_id = :o"),
            {"o": UUID(bytes=keyed_hash(e)[:16])},
        ).scalar_one()
        for e in emails
    ]
    assert audited == [1, 1, 1, 0, 0]
