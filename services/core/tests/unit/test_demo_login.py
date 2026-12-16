"""Open demo login (DEMO_VIEWER_EMAIL): POST /api/v1/auth/demo issues a session for one viewer,
no password. The database calls are faked; the app, AuthGate and the route are real."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from docintel.api import auth as auth_api
from docintel.api.app import create_app
from docintel.config import Settings

DEMO = "demo-viewer@docintel.local"
ORIGIN = "https://projects.nekosaif.com"


class Fake:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.users: dict[str, SimpleNamespace] = {}
        self.sessions: list[object] = []
        self.hits: list[str] = []
        self.exhausted: set[str] = set()  # key prefixes whose limit is spent

        async def find_user(email: str) -> SimpleNamespace | None:
            return self.users.get(email)

        async def hit(key: str, limit: int, window_s: int) -> bool:
            self.hits.append(key)
            return not any(key.startswith(p) for p in self.exhausted)

        async def create_session(user_id: object) -> str:
            self.sessions.append(user_id)
            return "tok"

        async def nothing(*_: object) -> None:
            return None

        monkeypatch.setattr(auth_api, "_find_user", find_user)
        monkeypatch.setattr(auth_api, "hit", hit)
        monkeypatch.setattr(auth_api, "unhit", nothing)
        monkeypatch.setattr(auth_api, "create_session", create_session)
        monkeypatch.setattr(auth_api, "audit", nothing)
        monkeypatch.setattr(auth_api, "keyed_hash", lambda v: v.encode())
        # a cheap stand-in for Argon2: only the real hash matches
        monkeypatch.setattr(auth_api, "verify_password", lambda pw, h: (pw, h) == ("pw", "real"))

    def add(self, email: str, role: str, *, disabled: bool = False) -> SimpleNamespace:
        u = SimpleNamespace(
            id=uuid4(),
            email=email,
            role=role,
            password_hash="real",  # noqa: S106 (test fixture)
            disabled_at=datetime.now(UTC) if disabled else None,
        )
        self.users[email] = u
        return u


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    return Fake(monkeypatch)


def _client(**settings: str) -> TestClient:
    app = create_app(Settings(PUBLIC_ORIGIN=ORIGIN, **settings))  # type: ignore[arg-type]
    return TestClient(app, base_url="https://testserver")


def _demo(c: TestClient, origin: str | None = ORIGIN) -> Any:
    return c.post("/api/v1/auth/demo", headers={"Origin": origin} if origin else {})


def test_off_by_default(fake: Fake) -> None:
    assert Settings().DEMO_VIEWER_EMAIL == ""
    fake.add(DEMO, "viewer")
    c = _client()
    assert c.get("/api/v1/auth/demo").status_code == 404
    r = c.post("/api/v1/auth/demo", headers={"Origin": ORIGIN})
    assert (r.status_code, r.json()) == (404, {"code": "not_found"})
    assert fake.sessions == []


def test_on_issues_a_viewer_session_without_a_password(fake: Fake) -> None:
    u = fake.add(DEMO, "viewer")
    c = _client(DEMO_VIEWER_EMAIL=DEMO)
    assert c.get("/api/v1/auth/demo").status_code == 204
    r = c.post("/api/v1/auth/demo", headers={"Origin": ORIGIN})
    assert r.status_code == 200
    assert r.json() == {"id": str(u.id), "email": DEMO, "role": "viewer"}
    assert r.headers["set-cookie"].startswith("__Host-session=tok; ")
    assert fake.sessions == [u.id]


@pytest.mark.parametrize("role", ["reviewer", "admin"])
def test_refuses_anyone_but_a_viewer(fake: Fake, role: str) -> None:
    fake.add(DEMO, role)
    r = _demo(_client(DEMO_VIEWER_EMAIL=DEMO))
    assert (r.status_code, r.json()) == (403, {"code": "forbidden"})
    assert fake.sessions == []


@pytest.mark.parametrize("disabled", [True, False])
def test_refuses_a_missing_or_disabled_user(fake: Fake, disabled: bool) -> None:
    if disabled:
        fake.add(DEMO, "viewer", disabled=True)
    assert _demo(_client(DEMO_VIEWER_EMAIL=DEMO)).status_code == 403
    assert fake.sessions == []


def test_origin_is_checked_like_login(fake: Fake) -> None:
    fake.add(DEMO, "viewer")
    c = _client(DEMO_VIEWER_EMAIL=DEMO)
    assert _demo(c, "https://evil.example").status_code == 403
    assert fake.sessions == []
    assert _demo(c, None).status_code == 200  # non-browser: no Origin


def test_per_ip_limit_of_its_own(fake: Fake) -> None:
    fake.add(DEMO, "viewer")
    c = _client(DEMO_VIEWER_EMAIL=DEMO)
    fake.exhausted = {"login"}  # password lockout spent: the demo does not care
    assert _demo(c).status_code == 200
    assert fake.hits and all(k.startswith("demo-ip:") for k in fake.hits)
    fake.exhausted = {"demo-ip:"}
    r = _demo(c)
    assert (r.status_code, r.json()) == (429, {"code": "rate_limited"})
    assert len(fake.sessions) == 1


def test_password_login_is_off_for_the_demo_user(fake: Fake) -> None:
    """Nobody can guess the demo user's password, so nobody can lock it out with wrong ones."""
    fake.add(DEMO, "viewer")
    fake.add("admin@x.example", "admin")
    c = _client(DEMO_VIEWER_EMAIL=DEMO)
    login = "/api/v1/auth/login"
    assert c.post(login, json={"email": DEMO.upper(), "password": "pw"}).status_code == 401
    assert c.post(login, json={"email": "admin@x.example", "password": "pw"}).status_code == 200
    # feature off: the same user signs in with its password as before
    c = _client()
    assert c.post(login, json={"email": DEMO, "password": "pw"}).status_code == 200
