import asyncio
from pathlib import Path

import pytest
from starlette.types import Message, Receive, Scope, Send

from docintel import cli
from docintel.auth.deps import AuthGate, origin_allowed, role_allows
from docintel.auth.passwords import hash_password, verify_password
from docintel.auth.sessions import API_KEY_RE, hmac_key, session_cookie

PUBLIC = "https://localhost:8443"


def test_argon2id_round_trip() -> None:
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert verify_password("correct horse battery", h)
    assert not verify_password("wrong", h)
    assert not verify_password("x", "not-a-hash")


def test_role_allows() -> None:
    assert role_allows("admin", "viewer") and role_allows("viewer", "viewer")
    assert not role_allows("viewer", "admin")
    assert not role_allows("root", "viewer")


def test_origin_allowed() -> None:
    assert origin_allowed(PUBLIC, None, PUBLIC)
    assert origin_allowed(None, f"{PUBLIC}/files?x=1", PUBLIC)
    assert origin_allowed(PUBLIC, "https://evil.example/", PUBLIC)  # Origin wins
    assert not origin_allowed(None, None, PUBLIC)
    assert not origin_allowed("null", None, PUBLIC)
    assert not origin_allowed(f"{PUBLIC}.evil", None, PUBLIC)
    assert not origin_allowed(None, "https://localhost:8443.evil/x", PUBLIC)
    assert not origin_allowed("http://localhost:8443", None, PUBLIC)


def test_origin_allowed_list() -> None:
    # The hosted demo: its public host plus the stack's own local site (make demo), comma-separated.
    both = "https://projects.nekosaif.com, https://localhost:8544/"
    assert origin_allowed("https://projects.nekosaif.com", None, both)
    assert origin_allowed("https://localhost:8544", None, both)
    referer = "https://projects.nekosaif.com/intelligent-invoice-system/files"
    assert origin_allowed(None, referer, both)
    assert not origin_allowed("https://localhost:8443", None, both)
    assert not origin_allowed("https://projects.nekosaif.com.evil", None, both)
    assert not origin_allowed("", None, ",")


def test_api_key_shape() -> None:
    assert API_KEY_RE.fullmatch("dk_" + "a-_Z9" * 8 + "abc")
    assert not API_KEY_RE.fullmatch("dk_short")
    assert not API_KEY_RE.fullmatch("xx_" + "a" * 43)


def test_session_cookie_flags() -> None:
    c = session_cookie("tok")
    assert c == "__Host-session=tok; Max-Age=43200; Path=/; HttpOnly; Secure; SameSite=Strict"
    assert "Max-Age=0" in session_cookie("", clear=True)


@pytest.mark.parametrize("answers", [["short-pw"], ["long-enough-pw", "different-pw!"]])
def test_cli_refuses_weak_or_mismatched_password(
    answers: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    it = iter(answers)
    monkeypatch.setattr(cli, "getpass", lambda _: next(it))
    with pytest.raises(SystemExit, match="refused"):
        cli.read_password()


def test_short_session_secret_is_refused(tmp_path: Path) -> None:
    short, ok = tmp_path / "short", tmp_path / "ok"
    short.write_text("x" * 31 + "\n")
    ok.write_text("x" * 32)
    with pytest.raises(RuntimeError, match=f"^session secret {short} is shorter"):
        hmac_key(short)
    with pytest.raises(RuntimeError, match="not readable"):
        hmac_key(tmp_path / "missing")
    assert hmac_key(ok) == b"x" * 32


def test_open_path_declared_too_large_is_refused_unread() -> None:
    sent: list[Message] = []

    async def receive() -> Message:
        raise AssertionError("the body must not be read")

    async def send(message: Message) -> None:
        sent.append(message)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError("the app must not run")

    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": [(b"content-length", b"200000000")],
    }
    asyncio.run(AuthGate(app)(scope, receive, send))
    assert sent[0]["status"] == 413 and sent[1]["body"] == b'{"code":"too_large"}'
