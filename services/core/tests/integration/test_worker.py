"""Foundation fixes from the milestone review (fm-foundation-fixes.md, Part F) on the worker:
one page per parser request (F1), supervision after database trouble (F2), lost enqueues (F3),
stuck `processing` files (F4), no document text in DBOS tables or logs (F5), the daily upload
quota (F8). Stack and fixtures as test_ingest.py."""

import base64
import binascii
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from docintel.pipeline import document, stages, workflows
from docintel.types import Span

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ingest import (  # type: ignore[import-not-found]
    _url,
    api,
    fast_retries,
    install,
    no_invoices,
    owner_db,
    reviewer,
    stack,
    unique,
    upload,
    wait_done,
)

from tests.fakes import FakeOcr, FakeParser

SENTINEL = f"zqxingest{uuid.uuid4().hex[:10]}"  # per run: older runs' rows never match
_ = (api, fast_retries, install, no_invoices, owner_db, reviewer, stack)  # fixtures in use


@pytest.mark.integration
def test_pages_are_requested_one_at_a_time(api: TestClient, install: Callable[..., None]) -> None:
    """F1: a batch is the queueing unit, but each parser request carries one page, so a worker
    holds one page PNG per batch, not eight."""
    fake = FakeParser(pages=10)
    install(fake, FakeOcr())
    f = wait_done(api, upload(api, unique(), "a.pdf"))
    assert (f["status"], f["pages_done"]) == ("completed", 10)
    asked = [c for c in fake.calls if c.startswith("POST /pdf/")]
    assert len(asked) == 10
    assert all("start={0}&end={0}".format(c.split("start=")[1].split("&")[0]) in c for c in asked)


def _stale(owner_db: Any, status: str) -> uuid.UUID:
    """A file row in `status` that nothing is working on, last touched an hour ago."""
    fid: uuid.UUID = owner_db.execute(
        text(
            "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix, status) "
            "VALUES (:s, 'x.pdf', 1, 'p', :st) RETURNING id"
        ),
        {"s": uuid.uuid4().hex, "st": status},
    ).scalar_one()
    owner_db.execute(text("ALTER TABLE files DISABLE TRIGGER files_set_updated_at"))
    try:
        owner_db.execute(
            text("UPDATE files SET updated_at = now() - interval '1 hour' WHERE id = :f"),
            {"f": fid},
        )
    finally:
        owner_db.execute(text("ALTER TABLE files ENABLE TRIGGER files_set_updated_at"))
    return fid


async def _run_supervise(suspects: dict[str, int] | None = None) -> dict[str, int]:
    return await workflows.supervise(suspects or {})


def _pending_row(c: Any, wid: str, version: str, name: str = "process_file") -> None:
    """A PENDING workflow_status row of this executor, as a workflow whose body died leaves."""
    from dbos._utils import GlobalParams

    c.execute(
        text(
            "INSERT INTO dbos.workflow_status (workflow_uuid, status, name, executor_id, "
            "application_version, created_at, updated_at) VALUES (:w, 'PENDING', :n, :e, :v, "
            "(extract(epoch from now()) * 1000)::bigint, "
            "(extract(epoch from now()) * 1000)::bigint)"
        ),
        {"w": wid, "n": name, "e": GlobalParams.executor_id, "v": version},
    )


@pytest.mark.integration
def test_supervision_fails_stuck_files_and_enqueues_lost_ones(
    api: TestClient, owner_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3 + F4: an `uploaded` row whose enqueue was lost gets its workflow; a `processing` row
    with no live workflow becomes failed/interrupted (so reprocess and erase work again)."""
    import asyncio

    stuck, lost = _stale(owner_db, "processing"), _stale(owner_db, "uploaded")
    enqueued: list[tuple[uuid.UUID, int, int]] = []

    async def record(file_id: uuid.UUID, run_no: int, size: int) -> None:
        enqueued.append((file_id, run_no, size))

    monkeypatch.setattr(workflows, "enqueue_file", record)
    try:
        asyncio.run(_run_supervise())
        row = owner_db.execute(
            text("SELECT status, error_code FROM files WHERE id = :f"), {"f": stuck}
        ).one()
        assert tuple(row) == ("failed", "interrupted")
        assert (lost, 1, 1) in enqueued
    finally:
        owner_db.execute(text("DELETE FROM files WHERE id IN (:a, :b)"), {"a": stuck, "b": lost})


@pytest.mark.integration
def test_supervision_restarts_the_worker_for_an_orphaned_workflow(stack: None) -> None:
    """F2: a PENDING workflow of this executor and this application version that is not
    running here (its body died on a database error) is seen in ORPHAN_PASSES passes in a row,
    then the worker exits so DBOS recovery resumes it."""
    import asyncio

    wid = f"orphan-{uuid.uuid4().hex}"
    sys_engine = create_engine(_url("owner", "docintel_dbos"), isolation_level="AUTOCOMMIT")
    with sys_engine.connect() as c:
        _pending_row(c, wid, workflows._version())
        try:
            seen = asyncio.run(_run_supervise())
            for n in range(1, workflows.ORPHAN_PASSES):
                assert seen[wid] == n  # a suspicion, not yet a restart
                if n + 1 < workflows.ORPHAN_PASSES:
                    seen = asyncio.run(_run_supervise(seen))
            with pytest.raises(SystemExit) as e:
                asyncio.run(_run_supervise(seen))
            assert e.value.code == 3
        finally:
            c.execute(text("DELETE FROM dbos.workflow_status WHERE workflow_uuid = :w"), {"w": wid})
    sys_engine.dispose()


@pytest.mark.integration
def test_older_version_workflow_never_restarts_and_its_file_is_interrupted(
    stack: None, owner_db: Any
) -> None:
    """Fix round 2 (Critical): DBOS recovers only the current application version. A PENDING
    workflow of an older version is never an orphan to restart for (the worker would exit every
    pass forever); its file, stuck `processing`, becomes failed / interrupted instead."""
    import asyncio

    fid = _stale(owner_db, "processing")
    wid = f"file:{fid}:1"
    sys_engine = create_engine(_url("owner", "docintel_dbos"), isolation_level="AUTOCOMMIT")
    with sys_engine.connect() as c:
        _pending_row(c, wid, "0-older")
        try:
            seen: dict[str, int] = {}
            for _ in range(workflows.ORPHAN_PASSES + 1):  # no SystemExit, ever
                seen = asyncio.run(_run_supervise(seen))
            assert wid not in seen
            row = owner_db.execute(
                text("SELECT status, error_code FROM files WHERE id = :f"), {"f": fid}
            ).one()
            assert tuple(row) == ("failed", "interrupted")
        finally:
            c.execute(text("DELETE FROM dbos.workflow_status WHERE workflow_uuid = :w"), {"w": wid})
            owner_db.execute(text("DELETE FROM files WHERE id = :f"), {"f": fid})
    sys_engine.dispose()


@pytest.mark.integration
def test_duplicate_upload_of_a_stranded_file_enqueues_it(
    api: TestClient, owner_db: Any, monkeypatch: pytest.MonkeyPatch, reviewer: str
) -> None:
    """F3: the same bytes again, while the first copy is still `uploaded` (its enqueue lost),
    start its workflow instead of leaving it stranded."""
    from docintel.api import files as files_api

    data = unique(b"%PDF-1.4 stranded ")
    calls: list[uuid.UUID] = []

    async def lost(file_id: uuid.UUID, run_no: int, size: int) -> None:
        calls.append(file_id)

    monkeypatch.setattr(files_api, "enqueue_file", lost)
    first = upload(api, data, "a.pdf")  # stays `uploaded`: its enqueue went nowhere
    r = api.post("/api/v1/files", files=[("files", ("b.pdf", data))])
    assert r.status_code == 202 and r.json()[0]["duplicate_of"] == first
    assert [str(c) for c in calls] == [first, first]


@pytest.mark.integration
def test_daily_upload_quota(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """F8 (spec §14): files per user per day; over the quota is 429 rate_limited and nothing
    is stored."""
    monkeypatch.setattr(api.app.state.settings, "UPLOAD_DAILY_LIMIT", 0)  # type: ignore[attr-defined]
    r = api.post("/api/v1/files", files=[("files", ("a.pdf", unique()))])
    assert (r.status_code, r.json()) == (429, {"code": "rate_limited"})


def _found(value: Any, needle: bytes) -> bool:
    """`needle` in a stored value, or inside a base64 payload (DBOS pickles workflow inputs,
    outputs and errors base64-encoded). As test_smart_search.py."""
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


class SentinelParser(FakeParser):
    def page(self, n: int) -> dict[str, object]:
        base = super().page(n)
        spans = [
            {"text": f"Invoice {SENTINEL} \x00\x1b page", "bbox": [50, 100, 400, 130], "conf": 1.0}
        ]
        return base | {"spans": spans}


@pytest.mark.integration
def test_no_document_text_in_workflow_tables_or_logs(
    api: TestClient,
    install: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F5 / spec §14: a page holding a sentinel, and a bug whose exception message quotes the
    page text, in the ingest path (page store) and the document path (extract). Neither the
    DBOS tables nor any log line may carry the sentinel; the steps fail as internal_error."""
    install(SentinelParser(pages=2), FakeOcr())
    real_store = stages._store_page
    raised = [False]

    async def leaky_store(f: Any, run_no: int, page: Any) -> None:
        if not raised[0]:
            raised[0] = True
            raise ValueError(f"cannot store {page.spans[0].text}")  # a bug quoting the page
        await real_store(f, run_no, page)

    async def leaky_extract(pages: Any, *_: Any) -> Any:
        raise RuntimeError(f"model choked on {pages[0].lines[0].text}")

    monkeypatch.setattr(stages, "_store_page", leaky_store)
    monkeypatch.setattr(document, "extract_document", leaky_extract)
    f = wait_done(api, upload(api, unique(), "s.pdf"))
    assert f["status"] in ("completed_with_errors", "failed")
    codes = {s["error_code"] for s in f["stages"] if s["status"] == "failed"}
    assert "internal_error" in codes
    assert leaks() == []
    assert [r.name for r in caplog.records if SENTINEL in r.getMessage()] == []
    assert Span(text="a\x00b\x1bc\x7fd", bbox=(0, 0, 1, 1), conf=1.0).text == "a b c d"


@pytest.mark.integration
@pytest.mark.skipif(
    not os.environ.get("DOCINTEL_TEST_COMPOSE_PROJECT"),
    reason="DOCINTEL_TEST_COMPOSE_PROJECT unset (the test stops and starts that project's db)",
)
def test_database_outage_mid_run(
    api: TestClient, install: Callable[..., None], owner_db: Any
) -> None:
    """F2 end to end: the database stops while a file is being acquired and comes back. The
    file must end in a final state, or supervision must ask for the restart that resumes it."""
    import asyncio

    project = os.environ["DOCINTEL_TEST_COMPOSE_PROJECT"]
    files = os.environ.get("DOCINTEL_TEST_COMPOSE_FILES", "compose.yaml").split(",")
    repo = Path(__file__).resolve().parents[4]
    compose = ["docker", "compose", "-p", project, *(x for f in files for x in ("-f", f))]

    class SlowParser(FakeParser):
        def page(self, n: int) -> dict[str, object]:
            time.sleep(1.0)
            return super().page(n)

    install(SlowParser(pages=6), FakeOcr())
    fid = upload(api, unique(), "slow.pdf")
    time.sleep(2.5)
    subprocess.run([*compose, "stop", "db"], cwd=repo, check=True, capture_output=True)  # noqa: S603
    time.sleep(8)
    subprocess.run([*compose, "start", "db"], cwd=repo, check=True, capture_output=True)  # noqa: S603
    owner_db.invalidate()  # its connection died with the server; the next use reconnects
    owner_db.rollback()
    end = time.monotonic() + 90
    suspects: dict[str, int] = {}
    while time.monotonic() < end:
        try:
            status = api.get(f"/api/v1/files/{fid}").json().get("status")
        except Exception:
            status = None
        if status in ("completed", "completed_with_errors", "failed"):
            return
        try:
            suspects = asyncio.run(_run_supervise(suspects))
        except SystemExit as e:
            assert e.code == 3  # the worker would restart; DBOS recovery resumes the file
            return
        except Exception:  # noqa: S110  (db still coming up)
            pass
        time.sleep(3)
    raise AssertionError(f"file {fid} neither finished nor triggered recovery")


@pytest.mark.integration
def test_smart_search_parsing_passes_the_llm_gate(
    stack: None, owner_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 2: the smart-search parse is an LLM call of the worker like any other, so it
    takes a slot of the process-wide gate (limits.py, B1)."""
    import asyncio
    from contextlib import asynccontextmanager
    from datetime import date

    from docintel import limits
    from docintel.ai.schema import ParsedQuery
    from docintel.search import requests as search_requests
    from tests.fakes import FakeLLM

    admitted: list[str] = []
    real = limits.admit

    @asynccontextmanager
    async def recording(name: str) -> Any:
        admitted.append(name)
        async with real(name):
            yield

    fake = FakeLLM({"query": ParsedQuery(**dict.fromkeys(ParsedQuery.model_fields))})
    monkeypatch.setattr(limits, "admit", recording)
    monkeypatch.setattr(search_requests, "llm", lambda: fake)
    uid = owner_db.execute(
        text("INSERT INTO users (email, role) VALUES (:e, 'viewer') RETURNING id"),
        {"e": f"gate-{uuid.uuid4().hex[:10]}@example.test"},
    ).scalar_one()
    try:
        rid = owner_db.execute(
            text(
                "INSERT INTO search_requests (user_id, query, today) "
                "VALUES (:u, 'catering', :d) RETURNING id"
            ),
            {"u": uid, "d": date(2026, 12, 13)},
        ).scalar_one()
        asyncio.run(search_requests._parse(rid))
        assert [c["stage"] for c in fake.calls] == ["query"] and admitted == ["llm"]
    finally:
        owner_db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
