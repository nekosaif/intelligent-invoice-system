import os
import ssl
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docintel.api.app import create_app
from docintel.config import Settings

REPO = Path(__file__).resolve().parents[4]
# Same variables as conftest.py and compose.test.yaml.
DB_PORT = os.environ.get("DOCINTEL_TEST_DB_PORT", "55432")
S3_PORT = os.environ.get("DOCINTEL_TEST_S3_PORT", "58333")


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Ports published by compose.test.yaml; password written by `make secrets`.
    password = (REPO / "secrets" / "db_app_password").read_text().strip()
    settings = Settings(
        DATABASE_URL=f"postgresql+psycopg://docintel_app:{password}@127.0.0.1:{DB_PORT}/docintel",
        S3_ENDPOINT=f"http://127.0.0.1:{S3_PORT}",
    )
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.mark.integration
def test_readyz_reports_dependencies(client: TestClient, migrated: None) -> None:
    assert client.get("/api/v1/readyz").json() == {"db": "ok", "blob": "ok"}


@pytest.mark.integration
def test_healthz(client: TestClient) -> None:
    assert client.get("/api/v1/healthz").json() == {"status": "ok"}


def test_readyz_is_503_when_dependencies_are_down() -> None:
    settings = Settings(
        DATABASE_URL="postgresql+psycopg://nobody:x@127.0.0.1:1/none",
        S3_ENDPOINT="http://127.0.0.1:1",
    )
    with TestClient(create_app(settings)) as c:
        r = c.get("/api/v1/readyz")
    assert (r.status_code, r.json()) == (503, {"db": "error", "blob": "error"})


def _edge(path: str) -> tuple[int, dict[str, str]]:
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # Caddy's internal CA
    try:
        with urllib.request.urlopen(f"https://localhost:8443{path}", context=ctx) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


@pytest.mark.integration
def test_edge_headers() -> None:
    status, api = _edge("/api/v1/healthz")
    assert status == 200
    assert api["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    _, page = _edge("/")  # the Next app sets the page CSP (nonce); Caddy only sets it on /api/*
    assert "'nonce-" in page["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in page["Content-Security-Policy"]
    assert "default-src 'none'" not in page["Content-Security-Policy"]
    for headers in (api, page):
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Strict-Transport-Security"].startswith("max-age=")
        assert headers["Referrer-Policy"] == "no-referrer"
        assert "Server" not in headers
