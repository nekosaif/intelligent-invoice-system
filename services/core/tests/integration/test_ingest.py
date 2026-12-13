"""Upload → process_file → pages, against the real schema, blob store and DBOS (system database
docintel_dbos). The parser and OCR are FakeParser/FakeOcr (httpx MockTransport) except in
test_real_parser_and_ocr. The worker runs in this process: DBOS executes the workflows on its
own event loop while TestClient drives the API.

Ports come from the environment so a private compose project can run these (ruling R43):
DOCINTEL_TEST_DB_PORT (default 55432), DOCINTEL_TEST_S3_PORT (58333), and for the real-service
test DOCINTEL_TEST_PARSER_URL / DOCINTEL_TEST_OCR_URL (skipped when unset). The DBOS system
tables must exist (`dbos migrate`, run here as docintel_owner).

The first tests (no integration mark) check the client error mapping with MockTransport only.
"""

import asyncio
import base64
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2
import pytest
from alembic.config import Config
from botocore.exceptions import EndpointConnectionError  # type: ignore[import-untyped]
from dbos import DBOS
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from alembic import command
from docintel import blob
from docintel.ai.schema import HeaderFields, InvoiceExtraction, PairVerdict
from docintel.api.app import create_app
from docintel.auth.passwords import hash_password
from docintel.clients import ocr as ocr_client
from docintel.clients import parser as parser_client
from docintel.clients.ocr import OcrClient
from docintel.clients.parser import ParserClient
from docintel.config import Settings, get_settings
from docintel.db.session import get_sessionmaker
from docintel.errors import PermanentError, TransientError
from docintel.pipeline import document, stages, workflows

# tests/integration has no __init__.py, so `tests` is importable only via the core directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.fakes import ROTATED_PNG, FakeLLM, FakeOcr, FakeParser

REPO = Path(__file__).resolve().parents[4]
CORE = REPO / "services" / "core"
DB_PORT = os.environ.get("DOCINTEL_TEST_DB_PORT", "55432")
S3_PORT = os.environ.get("DOCINTEL_TEST_S3_PORT", "58333")
REAL_PARSER = os.environ.get("DOCINTEL_TEST_PARSER_URL")
REAL_OCR = os.environ.get("DOCINTEL_TEST_OCR_URL")
PASSWORD = "pw-ingest-1"  # noqa: S105 (test fixture)
ORIGIN = {"Origin": "https://localhost:8443"}
DONE = {"completed", "completed_with_errors", "failed", "rejected"}


# --- client error mapping (no stack) ------------------------------------------------------------


def _status(code: int, body: object = None) -> httpx2.MockTransport:
    return httpx2.MockTransport(lambda _: httpx2.Response(code, json=body))


async def _no_repost() -> None:
    raise AssertionError("re-post not expected")


def test_parser_422_is_permanent_with_its_reason() -> None:
    c = ParserClient(transport=_status(422, {"reason": "encrypted"}))
    with pytest.raises(PermanentError) as e:
        asyncio.run(c.pages("pdf", "ab" * 32, 1, 1, _no_repost))
    assert e.value.code == "encrypted"


def test_parser_503_maps_busy_and_timeout() -> None:
    for reason, code in [("busy", "parser_overloaded"), ("timeout", "parser_timeout")]:
        c = ParserClient(transport=_status(503, {"reason": reason}))
        with pytest.raises(TransientError) as e:
            asyncio.run(c.pages("pdf", "ab" * 32, 1, 1, _no_repost))
        assert e.value.code == code


def test_parser_404_reposts_once() -> None:
    fake = FakeParser(pages=2, evict=True)
    fake.cache.add("ab" * 32)
    reposts = 0

    async def repost() -> None:
        nonlocal reposts
        reposts += 1
        fake.cache.add("ab" * 32)

    pages = asyncio.run(ParserClient(fake.transport).pages("pdf", "ab" * 32, 1, 2, repost))
    assert [p.page_no for p in pages] == [1, 2] and reposts == 1

    async def useless_repost() -> None:  # the blob vanishes again: transient
        pass

    fake.evict = True
    with pytest.raises(TransientError):
        asyncio.run(ParserClient(fake.transport).pages("pdf", "ab" * 32, 1, 1, useless_repost))


def test_ocr_errors() -> None:
    with pytest.raises(TransientError) as t:
        asyncio.run(OcrClient(_status(503, {"reason": "busy"})).read(b"png"))
    with pytest.raises(PermanentError) as p:
        asyncio.run(OcrClient(_status(422, {"reason": "not_a_png"})).read(b"png"))
    assert (t.value.code, p.value.code) == ("ocr_unavailable", "not_a_png")


def test_large_files_get_their_own_queue() -> None:
    assert workflows.queue_for(100 * 1024 * 1024) == "files"
    assert workflows.queue_for(100 * 1024 * 1024 + 1) == "large_files"


# --- stack fixtures ---------------------------------------------------------------------------


def _secret(name: str) -> str:
    return (REPO / "secrets" / name).read_text().strip()


def _url(role: str, db: str = "docintel", driver: str = "postgresql+psycopg") -> str:
    return f"{driver}://docintel_{role}:{_secret(f'db_{role}_password')}@127.0.0.1:{DB_PORT}/{db}"


def _clear_caches() -> None:
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()
    workflows.dbos_client.cache_clear()


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Env for the app role, schema migrated (alembic + dbos, as owner), DBOS launched here."""
    secret = tmp_path_factory.mktemp("s") / "session_secret"
    secret.write_text(base64.b64encode(os.urandom(48)).decode())
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("DATABASE_URL", _url("app"))
        mp.setenv("S3_ENDPOINT", f"http://127.0.0.1:{S3_PORT}")
        mp.setenv("S3_ACCESS_KEY_FILE", str(REPO / "secrets" / "s3_access_key"))
        mp.setenv("S3_SECRET_KEY_FILE", str(REPO / "secrets" / "s3_secret_key"))
        mp.setenv("MASTER_KEY_FILE", str(REPO / "secrets" / "master_key"))
        mp.setenv("SESSION_SECRET_FILE", str(secret))
        _clear_caches()
        engine = create_engine(_url("owner"))
        cfg = Config(CORE / "alembic.ini")
        cfg.attributes["connection"] = engine
        command.upgrade(cfg, "head")
        engine.dispose()
        dbos_cli = Path(sys.executable).parent / "dbos"
        sys_url = _url("owner", "docintel_dbos", "postgresql")
        subprocess.run([dbos_cli, "migrate", "-s", sys_url], check=True, capture_output=True)  # noqa: S603
        workflows.launch()
        yield
        DBOS.destroy()
        _clear_caches()


_NULL: dict[str, Any] = {"raw_text": None, "evidence": [], "value": None}
_NO_FIELDS = HeaderFields.model_validate(dict.fromkeys(HeaderFields.model_fields, _NULL))


@pytest.fixture(autouse=True)
def no_invoices(monkeypatch: pytest.MonkeyPatch) -> None:
    """Task 18 runs documents after acquisition: here every page pair continues one document of
    type "other" (no invoice), so these tests see acquisition only and never call a real LLM."""
    monkeypatch.setattr(
        document,
        "LLM",
        FakeLLM(
            {
                "segment": PairVerdict(same_document=True, reason="test"),
                "extract": InvoiceExtraction(
                    document_type="other", fields=_NO_FIELDS, line_items=[]
                ),
                "verify": _NO_FIELDS,
            }
        ),
    )


def acquisition(f: dict[str, Any]) -> list[dict[str, Any]]:
    """The file's inspect and acquire stage rows (documents add their own after these)."""
    return [s for s in f["stages"] if s["stage"] in ("inspect", "acquire")]


@pytest.fixture
def fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stages, "RETRY_BASE_S", 0.01)


@pytest.fixture
def owner_db(stack: None) -> Iterator[Any]:
    engine = create_engine(_url("owner"), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        yield conn
    engine.dispose()


@pytest.fixture
def reviewer(owner_db: Any) -> Iterator[str]:
    email = f"ingest-{uuid.uuid4().hex[:12]}@example.test"
    uid = owner_db.execute(
        text(
            "INSERT INTO users (email, password_hash, role) "
            "VALUES (:e, :h, 'reviewer') RETURNING id"
        ),
        {"e": email, "h": hash_password(PASSWORD)},
    ).scalar_one()
    yield email
    prefixes = owner_db.execute(
        text("SELECT blob_prefix FROM files WHERE uploaded_by = :u"), {"u": uid}
    ).scalars()
    for p in prefixes:
        asyncio.run(blob.delete_prefix(p + "/"))
    owner_db.execute(text("DELETE FROM files WHERE uploaded_by = :u"), {"u": uid})
    owner_db.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})


def _client(email: str, settings: Settings | None = None) -> TestClient:
    _clear_caches()
    c = TestClient(create_app(settings), base_url="https://testserver")
    r = c.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    c.headers.update(ORIGIN)
    return c


@pytest.fixture
def api(stack: None, reviewer: str, fast_retries: None) -> Iterator[TestClient]:
    with _client(reviewer) as c:
        yield c


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def put(parser: FakeParser | None = None, ocr: FakeOcr | None = None) -> None:
        monkeypatch.setattr(parser_client, "TRANSPORT", parser.transport if parser else None)
        monkeypatch.setattr(ocr_client, "TRANSPORT", ocr.transport if ocr else None)

    return put


def unique(prefix: bytes = b"%PDF-1.4 fake ") -> bytes:
    return prefix + uuid.uuid4().hex.encode()


def upload(api: TestClient, data: bytes, name: str) -> str:
    r = api.post("/api/v1/files", files=[("files", (name, data))])
    assert r.status_code == 202, r.text
    fid: str = r.json()[0]["id"]
    return fid


def wait_done(api: TestClient, fid: str, timeout: float = 60) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        f: dict[str, Any] = api.get(f"/api/v1/files/{fid}").json()
        if f["status"] in DONE:
            return f
        time.sleep(0.1)
    raise AssertionError(f"file {fid} still {f['status']} after {timeout}s")


# --- the brief's tests ------------------------------------------------------------------------


@pytest.mark.integration
def test_digital_pdf_completes(api: TestClient, install: Callable[..., None]) -> None:
    fake_parser, fake_ocr = FakeParser(pages=3), FakeOcr()
    install(fake_parser, fake_ocr)
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["page_count"], f["pages_done"]) == ("completed", 3, 3)
    assert fake_ocr.calls == 0
    assert (f["kind"], f["original_name"], f["error_code"], f["current_stage"]) == (
        "pdf",
        "a.pdf",
        None,
        None,
    )
    assert [(s["stage"], s["status"], s["attempt"], s["run_no"]) for s in f["stages"]][:3] == [
        ("inspect", "succeeded", 1, 1),
        ("acquire", "succeeded", 1, 1),
        ("segment", "succeeded", 1, 1),
    ]
    assert [(d["page_from"], d["page_to"], d["invoice_id"]) for d in f["documents"]] == [
        (1, 3, None)
    ]
    assert f["run_no"] == 1
    listed = api.get("/api/v1/files", params={"status": "completed"}).json()
    assert fid in [i["id"] for i in listed["items"]] and listed["total"] >= 1
    assert "stages" not in listed["items"][0]


@pytest.mark.integration
def test_text_layer_pages_are_stored_with_lines(
    api: TestClient, install: Callable[..., None], owner_db: Any
) -> None:
    fake_parser = FakeParser(pages=2)
    install(fake_parser, FakeOcr())
    fid = upload(api, unique(), "a.pdf")
    wait_done(api, fid)
    rows = owner_db.execute(
        text(
            "SELECT page_no, source, width, image_key, lines FROM pages WHERE file_id = :f "
            "ORDER BY page_no"
        ),
        {"f": fid},
    ).all()
    assert [(r.page_no, r.source, r.width) for r in rows] == [(1, "text_layer", 1000)] * 1 + [
        (2, "text_layer", 1000)
    ]
    prefix, wrapped = owner_db.execute(
        text("SELECT blob_prefix, wrapped_dek FROM files WHERE id = :f"), {"f": fid}
    ).one()
    assert rows[0].image_key == f"{prefix}/pages/1.png"
    assert rows[0].lines[0]["id"] == "p1l1" and rows[0].lines[0]["text"].startswith(
        "Invoice page 1"
    )
    dek = blob.unwrap(wrapped, prefix.encode())
    assert asyncio.run(blob.get_bytes(rows[0].image_key, dek)).startswith(b"\x89PNG")
    # A rerun of the batch (restart) skips the finished pages: no new page requests.
    before = fake_parser.count("POST /pdf/")
    asyncio.run(stages.acquire(uuid.UUID(fid), 1, 1, 2, attempt=1))
    assert fake_parser.count("POST /pdf/") == before
    assert asyncio.run(stages.missing(uuid.UUID(fid), 1, 2)) == []


@pytest.mark.integration
def test_corrupt_file_is_rejected_without_retry(
    api: TestClient, install: Callable[..., None]
) -> None:
    fake_parser = FakeParser(reject="corrupt")
    install(fake_parser, FakeOcr())
    fid = upload(api, unique(b"junk"), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["error_code"]) == ("rejected", "corrupt")
    assert [s["attempt"] for s in f["stages"]] == [1]
    assert fake_parser.count("POST /blobs") == 1


@pytest.mark.integration
def test_ocr_outage_is_retried(api: TestClient, install: Callable[..., None]) -> None:
    fake_ocr = FakeOcr(fail=2)
    install(FakeParser(pages=1, scanned=frozenset({1})), fake_ocr)
    fid = upload(api, unique(), "s.pdf")
    f = wait_done(api, fid)
    assert f["status"] == "completed" and fake_ocr.calls == 3
    assert [(s["stage"], s["attempt"], s["status"], s["error_code"]) for s in acquisition(f)] == [
        ("inspect", 1, "succeeded", None),
        ("acquire", 1, "failed", "ocr_unavailable"),
        ("acquire", 2, "failed", "ocr_unavailable"),
        ("acquire", 3, "succeeded", None),
    ]


@pytest.mark.integration
def test_ocr_page_discards_text_layer_and_keeps_rotated_image(
    api: TestClient, install: Callable[..., None], owner_db: Any
) -> None:
    install(FakeParser(pages=1, scanned=frozenset({1})), FakeOcr(rotate=True))
    fid = upload(api, unique(), "s.pdf")
    assert wait_done(api, fid)["status"] == "completed"
    page = owner_db.execute(
        text(
            "SELECT p.source, p.engine, p.width, p.height, p.lines, p.mean_conf, p.image_key, "
            "f.blob_prefix, f.wrapped_dek FROM pages p JOIN files f ON f.id = p.file_id "
            "WHERE p.file_id = :f"
        ),
        {"f": fid},
    ).one()
    assert (page.source, page.engine, page.width, page.height) == ("ocr", "rapidocr", 1400, 1000)
    assert [ln["text"].split() for ln in page.lines] == [["OCR", "TOTAL", "42.00"]]
    assert page.mean_conf == pytest.approx(0.895)
    dek = blob.unwrap(page.wrapped_dek, page.blob_prefix.encode())
    assert asyncio.run(blob.get_bytes(page.image_key, dek)) == ROTATED_PNG


@pytest.mark.integration
def test_same_bytes_twice_is_a_duplicate(api: TestClient, install: Callable[..., None]) -> None:
    install(FakeParser(pages=3), FakeOcr())
    data = unique(b"same ")
    a = upload(api, data, "a.pdf")
    r = api.post("/api/v1/files", files=[("files", ("b.pdf", data))])
    assert r.status_code == 202 and r.json()[0]["duplicate_of"] == a
    wait_done(api, a)


@pytest.mark.integration
def test_oversize_is_413(stack: None, reviewer: str, install: Callable[..., None]) -> None:
    install(FakeParser(), FakeOcr())
    _clear_caches()
    with _client(reviewer, Settings(MAX_FILE_MB=1)) as c:
        r = c.post("/api/v1/files", files=[("files", ("big.pdf", b"x" * 2_000_000))])
        assert (r.status_code, r.json()) == (413, {"code": "too_large"})
        assert c.get("/api/v1/files").json()["total"] >= 0


@pytest.mark.integration
def test_one_bad_page_does_not_fail_the_file(api: TestClient, install: Callable[..., None]) -> None:
    install(FakeParser(pages=3, crash_pages=frozenset({2})), FakeOcr())
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["pages_done"], f["page_count"]) == ("completed_with_errors", 2, 3)
    failed = [s for s in f["stages"] if s["status"] == "failed"]
    assert {s["error_code"] for s in failed} == {"corrupt"} and f["error_code"] == "page_failed"


@pytest.mark.integration
def test_a_page_that_always_times_out_does_not_fail_the_file(
    api: TestClient, install: Callable[..., None]
) -> None:
    install(FakeParser(pages=3, timeout_pages=frozenset({2})), FakeOcr())
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["pages_done"], f["page_count"]) == ("completed_with_errors", 2, 3)
    batch = [s["attempt"] for s in f["stages"] if s["stage"] == "acquire"][:5]
    assert batch == [1, 2, 3, 4, 5]  # the range, then each page alone
    assert {s["error_code"] for s in f["stages"] if s["status"] == "failed"} == {"parser_timeout"}
    assert f["error_code"] == "parser_timeout"  # every failed page failed transiently


# --- fix round 1 ---------------------------------------------------------------------------


@pytest.mark.integration
def test_blob_store_blip_is_retried(
    api: TestClient, install: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    install(FakeParser(pages=2), FakeOcr())
    real, blips = blob.put_stream, [2]

    async def flaky(key: str, *a: Any, **k: Any) -> Any:
        if "/pages/" in key and blips[0]:
            blips[0] -= 1
            raise EndpointConnectionError(endpoint_url="http://blob")
        return await real(key, *a, **k)

    monkeypatch.setattr(blob, "put_stream", flaky)
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["pages_done"]) == ("completed", 2)
    assert [(s["attempt"], s["status"], s["error_code"]) for s in acquisition(f)[1:]] == [
        (1, "failed", "blob_unavailable"),
        (2, "failed", "blob_unavailable"),
        (3, "succeeded", None),
    ]


@pytest.mark.integration
def test_parser_down_during_pages_is_not_split(
    api: TestClient, install: Callable[..., None]
) -> None:
    fake = FakeParser(pages=3, busy_pages=frozenset({2}))
    install(fake, FakeOcr())
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    # Pages go one per request (F1): page 1 is stored before the parser turns busy on page 2;
    # pages 2-3 fail with the transient code, never tried one by one.
    assert (f["status"], f["error_code"], f["pages_done"]) == (
        "completed_with_errors",
        "parser_overloaded",
        1,
    )
    assert [s["attempt"] for s in f["stages"] if s["stage"] == "acquire"] == [1, 2, 3, 4, 5]


@pytest.mark.integration
def test_our_own_fault_fails_instead_of_rejecting(
    api: TestClient, install: Callable[..., None]
) -> None:
    install(FakeParser(garbage=True), FakeOcr())
    f = wait_done(api, upload(api, unique(), "a.pdf"))
    assert (f["status"], f["error_code"]) == ("failed", "parser_bad_response")


def _original_prefixes() -> set[str]:
    async def run() -> set[str]:
        out: set[str] = set()
        async with blob._client() as s3:
            pages = s3.get_paginator("list_objects_v2").paginate(
                Bucket=get_settings().S3_BUCKET, Prefix="files/"
            )
            async for page in pages:
                out |= {o["Key"].rsplit("/", 1)[0] for o in page.get("Contents", [])}
        return out

    return asyncio.run(run())


@pytest.mark.integration
def test_concurrent_identical_uploads_make_one_file(
    api: TestClient, install: Callable[..., None], monkeypatch: pytest.MonkeyPatch, owner_db: Any
) -> None:
    install(FakeParser(pages=1), FakeOcr())
    real, barrier = blob.put_stream, asyncio.Barrier(2)

    async def both_staged(key: str, *a: Any, **k: Any) -> Any:
        out = await real(key, *a, **k)
        if key.endswith("/original"):  # neither inserts until both are stored
            await asyncio.wait_for(barrier.wait(), 10)
        return out

    monkeypatch.setattr(blob, "put_stream", both_staged)
    before, data = _original_prefixes(), unique(b"twin ")
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda n: api.post("/api/v1/files", files=[("files", (n, data))]).json()[0],
                ["a.pdf", "b.pdf"],
            )
        )
    ids = {r["id"] for r in results}
    assert len(ids) == 1 and sorted(r["duplicate_of"] is None for r in results) == [False, True]
    fid = ids.pop()
    wait_done(api, fid)
    prefix = owner_db.execute(
        text("SELECT blob_prefix FROM files WHERE id = :f"), {"f": fid}
    ).scalar_one()
    rows = owner_db.execute(
        text("SELECT count(*) FROM files WHERE sha256 = encode(sha256(:d), 'hex')"), {"d": data}
    ).scalar_one()
    assert rows == 1
    assert {p.split("/pages")[0] for p in _original_prefixes() - before} == {prefix}


@pytest.mark.integration
def test_parts_must_be_named_files_with_a_filename(
    api: TestClient, install: Callable[..., None]
) -> None:
    install(FakeParser(), FakeOcr())
    before = _original_prefixes()
    good = ("files", ("a.pdf", unique()))
    for bad in [("other", ("x.pdf", b"x")), ("files", (None, b"x"))]:
        r = api.post("/api/v1/files", files=[good, bad])
        assert (r.status_code, r.json()) == (422, {"code": "invalid_request", "detail": "files"})
    assert _original_prefixes() == before  # the good part's blob was discarded too


@pytest.mark.integration
def test_an_interrupted_attempt_row_is_closed(api: TestClient, owner_db: Any) -> None:
    fid = owner_db.execute(
        text(
            "INSERT INTO files (sha256, original_name, size_bytes, blob_prefix) "
            "VALUES (:s, 'x.pdf', 1, 'p') RETURNING id"
        ),
        {"s": uuid.uuid4().hex},
    ).scalar_one()
    try:
        owner_db.execute(
            text(
                "INSERT INTO stage_runs (file_id, run_no, stage, status, attempt) "
                "VALUES (:f, 1, 'acquire', 'running', 2)"
            ),
            {"f": fid},
        )

        async def rerun() -> None:
            async with stages.stage(fid, "acquire", run_no=1, attempt=2):
                pass

        asyncio.run(rerun())
        rows = owner_db.execute(
            text("SELECT status, error_code FROM stage_runs WHERE file_id = :f ORDER BY id"),
            {"f": fid},
        ).all()
        assert [tuple(r) for r in rows] == [("failed", "interrupted"), ("succeeded", None)]
    finally:
        owner_db.execute(text("DELETE FROM files WHERE id = :f"), {"f": fid})


# --- further contract checks ------------------------------------------------------------------


@pytest.mark.integration
def test_parser_overload_fails_the_file_after_five_attempts(
    api: TestClient, install: Callable[..., None]
) -> None:
    install(FakeParser(busy=99), FakeOcr())
    fid = upload(api, unique(), "a.pdf")
    f = wait_done(api, fid)
    assert (f["status"], f["error_code"]) == ("failed", "parser_overloaded")
    assert [s["attempt"] for s in f["stages"]] == [1, 2, 3, 4, 5]


@pytest.mark.integration
def test_spreadsheet_stores_sheets_meta_and_stops(
    api: TestClient, install: Callable[..., None], owner_db: Any
) -> None:
    meta = [{"index": 0, "name": "Invoices", "n_rows": 10, "n_cols": 4}]
    install(FakeParser(kind="xlsx", sheets_meta=meta), FakeOcr())
    fid = upload(api, unique(b"PK fake "), "r.xlsx")
    f = wait_done(api, fid)
    assert (f["status"], f["kind"], f["page_count"], f["pages_done"]) == (
        "completed",
        "xlsx",
        None,
        0,
    )
    stored = owner_db.execute(
        text("SELECT metrics FROM stage_runs WHERE file_id = :f AND stage = 'inspect'"), {"f": fid}
    ).scalar_one()
    assert stored["sheets_meta"] == meta


@pytest.mark.integration
def test_upload_rejects_bad_requests(api: TestClient) -> None:
    assert (
        api.post("/api/v1/files", content=b"x", headers={"content-type": "text/plain"}).status_code
        == 422
    )
    too_many = [("files", (f"{i}.pdf", b"x")) for i in range(51)]
    r = api.post("/api/v1/files", files=too_many)
    assert (r.status_code, r.json()["code"]) == (422, "too_many_files")
    assert api.get(f"/api/v1/files/{uuid.uuid4()}").status_code == 404


# --- the real parser and OCR containers -------------------------------------------------------


def _pdf(*pages: str) -> bytes:
    """A minimal valid PDF, one Helvetica line per page."""
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
    ]
    for i, line in enumerate(pages):
        stream = f"BT /F1 28 Tf 72 700 Td ({line}) Tj ET".encode()
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 {3 + 2 * n} 0 R >> >> >>".encode()
        )
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


@pytest.mark.integration
@pytest.mark.skipif(not (REAL_PARSER and REAL_OCR), reason="DOCINTEL_TEST_PARSER_URL/OCR_URL unset")
def test_real_parser_and_ocr(
    stack: None, reviewer: str, fast_retries: None, owner_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARSER_URL", REAL_PARSER or "")
    monkeypatch.setenv("OCR_URL", REAL_OCR or "")
    tag = uuid.uuid4().hex[:8].upper()
    data = _pdf(f"Invoice INV-{tag} Total due 1234.50 EUR", "INV 42")  # page 2: < 20 chars -> OCR
    with _client(reviewer) as api:
        fid = upload(api, data, "real.pdf")
        f = wait_done(api, fid, timeout=170)
    assert (f["status"], f["kind"], f["page_count"], f["pages_done"]) == ("completed", "pdf", 2, 2)
    rows = owner_db.execute(
        text(
            "SELECT page_no, source, engine, lines FROM pages WHERE file_id = :f ORDER BY page_no"
        ),
        {"f": fid},
    ).all()
    assert (rows[0].source, rows[1].source, rows[1].engine) == ("text_layer", "ocr", "rapidocr")
    assert f"INV-{tag}" in rows[0].lines[0]["text"]
    assert "INV" in " ".join(ln["text"] for ln in rows[1].lines)  # RapidOCR read the image
