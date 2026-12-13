"""Smart-mode parsing through the worker (ruling R42), against the real schema and DBOS.

The api inserts a search_requests row, enqueues `parse_search_request(request_id)` on queue
`query` and polls the row; the worker (DBOS in this process, the fake LLM) writes the parse back.
The query text must never reach DBOS's system tables or the logs."""

import base64
import binascii
import hashlib
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic.config import Config
from dbos import DBOS
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, text

from alembic import command
from docintel.ai.schema import ParsedQuery
from docintel.api import search as search_api
from docintel.api.app import create_app
from docintel.clients import embed as embed_client
from docintel.config import get_settings
from docintel.db.session import get_sessionmaker
from docintel.pipeline import workflows
from docintel.search import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.fakes import FakeLLM

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[4]
DB_PORT = os.environ.get("DOCINTEL_TEST_DB_PORT", "55432")
SENTINEL = "zqxsentinel"  # a word no fixture or library ever prints


def _url(role: str, db: str = "docintel", driver: str = "postgresql+psycopg") -> str:
    pw = (REPO / "secrets" / f"db_{role}_password").read_text().strip()
    return f"{driver}://docintel_{role}:{pw}@127.0.0.1:{DB_PORT}/{db}"


def parsed_query(**kw: Any) -> ParsedQuery:
    return ParsedQuery(**(dict.fromkeys(ParsedQuery.model_fields) | kw))


def _clear_caches() -> None:
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()
    workflows.dbos_client.cache_clear()


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """App role env, schema migrated (alembic + dbos, as owner), DBOS launched in-process with
    the `query` queue registered as the worker will (workflows.register_queues + register)."""
    secret = tmp_path_factory.mktemp("s") / "session_secret"
    secret.write_text(base64.b64encode(os.urandom(48)).decode())
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("DATABASE_URL", _url("app"))
        mp.setenv("SESSION_SECRET_FILE", str(secret))
        _clear_caches()
        engine = create_engine(_url("owner"))
        cfg = Config(REPO / "services" / "core" / "alembic.ini")
        cfg.attributes["connection"] = engine
        command.upgrade(cfg, "head")
        engine.dispose()
        dbos_cli = Path(sys.executable).parent / "dbos"
        sys_url = _url("owner", "docintel_dbos", "postgresql")
        subprocess.run([dbos_cli, "migrate", "-s", sys_url], check=True, capture_output=True)  # noqa: S603
        workflows.launch()
        requests.register()
        yield
        DBOS.destroy()
        _clear_caches()


@pytest.fixture
def owner() -> Iterator[Connection]:
    engine = create_engine(_url("owner"), isolation_level="AUTOCOMMIT")
    with engine.connect() as c:
        yield c
    engine.dispose()


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    fake = FakeLLM({"query": parsed_query()})
    monkeypatch.setattr(requests, "llm", lambda: fake)

    async def embed(inputs: Any, timeout: float | None = None) -> list[list[float]]:
        return [[1.0] + [0.0] * 1023 for _ in inputs]

    monkeypatch.setattr(embed_client, "post_embed", embed)
    return fake


@pytest.fixture
def api(stack: None, owner: Connection) -> Iterator[TestClient]:
    uid = owner.execute(
        text("INSERT INTO users (email, role) VALUES (:e, 'viewer') RETURNING id"),
        {"e": f"smart-{uuid4().hex[:12]}@example.test"},
    ).scalar_one()
    key = "dk_" + "B" * 11 + uuid4().hex
    owner.execute(
        text("INSERT INTO api_keys (key_sha256, user_id, name) VALUES (:h, :u, 't')"),
        {"h": hashlib.sha256(key.encode()).hexdigest(), "u": uid},
    )
    with TestClient(
        create_app(), base_url="https://testserver", headers={"Authorization": f"Bearer {key}"}
    ) as c:
        c.user_id = uid  # type: ignore[attr-defined]
        yield c
    owner.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})


def _rows(owner: Connection, uid: Any) -> int:
    q = text("SELECT count(*) FROM search_requests WHERE user_id = :u")
    return int(owner.execute(q, {"u": uid}).scalar_one())


def logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Log records naming the sentinel, except the test client's own request lines (the
    server's access log drops query strings: docintel.logging)."""
    return [r.name for r in caplog.records if SENTINEL in r.getMessage() and r.name != "httpx2"]


def _found(value: Any, needle: bytes) -> bool:
    """`needle` in a value as stored, or inside a base64 payload (DBOS pickles workflow
    inputs, outputs and errors and stores them base64-encoded)."""
    if isinstance(value, dict | list):
        items = value.values() if isinstance(value, dict) else value
        return any(_found(v, needle) for v in items)
    if not isinstance(value, str):
        return False
    if needle in value.encode():
        return True
    try:
        return needle in base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return False


def leaks(needle: str = SENTINEL) -> list[str]:
    """dbos.* tables holding `needle` in any column, plain or base64-decoded."""
    sys_engine = create_engine(_url("owner", "docintel_dbos"))
    with sys_engine.connect() as c:
        tables = list(
            c.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'dbos'")
            ).scalars()
        )
        hits = [
            t
            for t in tables
            if any(
                _found(row, needle.encode())
                for row in c.execute(text(f'SELECT row_to_json(x) FROM dbos."{t}" x')).scalars()  # noqa: S608
            )
        ]
    sys_engine.dispose()
    return hits


@DBOS.workflow(name="t21b_canary")
def canary(word: str) -> str:
    return word


def test_leak_scan_sees_dbos_payloads(stack: None) -> None:
    """Positive control: a word passed as a workflow argument is found by the scan."""
    word = f"zqxcanary{uuid4().hex[:8]}"
    assert DBOS.start_workflow(canary, word).get_result() == word
    assert "workflow_input" in leaks(word)


def test_smart_query_round_trip(
    api: TestClient, llm: FakeLLM, owner: Connection, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    llm.responses["query"] = parsed_query(
        semantic_query=f"{SENTINEL} catering", min_total=Decimal(500), currency="eur"
    )
    r = api.get("/api/v1/search", params={"q": f"{SENTINEL} catering over 500", "mode": "smart"})
    body = r.json()
    assert r.status_code == 200 and "smart_limited" not in body, body
    assert body["parsed"]["currency"] == "EUR" and body["parsed"]["min_total"] == "500"
    assert llm.calls[0]["stage"] == "query" and SENTINEL in str(llm.calls[0]["text"])
    assert _rows(owner, api.user_id) == 0  # type: ignore[attr-defined]  # read + deleted
    assert leaks() == [] and logged(caplog) == []


def test_smart_query_parse_usage_is_recorded(
    api: TestClient, llm: FakeLLM, owner: Connection
) -> None:
    """I10: the parse call's usage is an extraction_runs row of no document (cost totals count
    it); the row never carries the query text."""
    q = text(
        "SELECT count(*) FROM extraction_runs WHERE document_id IS NULL "
        "AND raw_output->>'stage' = 'query'"
    )
    before = owner.execute(q).scalar_one()
    r = api.get("/api/v1/search", params={"q": f"{SENTINEL} lunch", "mode": "smart"})
    assert r.status_code == 200 and "smart_limited" not in r.json()
    assert owner.execute(q).scalar_one() == before + 1
    rows = owner.execute(text("SELECT row_to_json(r)::text FROM extraction_runs r")).scalars()
    assert not any(SENTINEL in row for row in rows)


def test_smart_query_failure_falls_back(
    api: TestClient, llm: FakeLLM, owner: Connection, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    # an exception whose message carries the query text must not leak either
    llm.responses["query"] = ValueError(f"model echoed {SENTINEL} refused")
    r = api.get("/api/v1/search", params={"q": f"{SENTINEL} refused", "mode": "smart"})
    body = r.json()
    assert r.status_code == 200 and body["smart_limited"] is True and body["parsed"] is None
    assert _rows(owner, api.user_id) == 0  # type: ignore[attr-defined]
    assert leaks() == [] and logged(caplog) == []


def test_smart_query_timeout_falls_back_and_worker_noops(
    api: TestClient, llm: FakeLLM, owner: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_api, "POLL_TIMEOUT_S", 0.3)
    llm.delay = 1.5
    t0 = time.monotonic()
    r = api.get("/api/v1/search", params={"q": f"{SENTINEL} slow", "mode": "smart"})
    assert time.monotonic() - t0 < 1.5
    assert r.status_code == 200 and r.json()["smart_limited"] is True
    assert _rows(owner, api.user_id) == 0  # type: ignore[attr-defined]  # deleted on timeout
    end = time.monotonic() + 10
    while time.monotonic() < end and not llm.calls:
        time.sleep(0.1)
    time.sleep(llm.delay + 0.5)  # the late parse finds its row gone and writes nothing
    assert len(llm.calls) == 1 and _rows(owner, api.user_id) == 0  # type: ignore[attr-defined]
    assert leaks() == []


def test_worker_ignores_a_missing_row(stack: None, llm: FakeLLM) -> None:
    handle = DBOS.start_workflow(requests.parse_search_request, uuid4())
    assert handle.get_result() is None and llm.calls == []


def test_query_queue(stack: None) -> None:
    requests.register()  # idempotent: the worker may call it again
    q = DBOS.retrieve_queue(requests.QUEUE)
    assert q is not None and q.global_concurrency == 1
    assert q.limiter == {"limit": requests.QUERY_RPM, "period": 60.0}


def test_smart_mode_without_text_is_a_listing(api: TestClient, llm: FakeLLM) -> None:
    r = api.get("/api/v1/search", params={"mode": "smart", "currency": "EUR"})
    assert r.status_code == 200 and "smart_limited" not in r.json() and llm.calls == []
