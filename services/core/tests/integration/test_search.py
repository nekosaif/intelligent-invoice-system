"""Search against the real schema (make up-test). No async plugin: each test drives one event
loop, seeds its own invoices inside one transaction and rolls it back, so nothing leaks into the
shared database. The embedder is a deterministic fake: listed keywords map to fixed axes."""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterator, Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from docintel.ai.schema import ParsedQuery
from docintel.api import search as search_api
from docintel.auth.deps import Me
from docintel.clients import embed as embed_client
from docintel.config import get_settings
from docintel.db.models import Document, File, Invoice, LineItem, Page, ValidationIssue
from docintel.db.session import get_sessionmaker
from docintel.errors import TransientError
from docintel.pipeline.ground import normalize_number, normalize_supplier
from docintel.search.embed import QUERY_INSTRUCTION, index_invoice
from docintel.search.query import SearchParams, _trigram, search

pytestmark = pytest.mark.integration

# "cloud hosting", "AWS", "EC2" share one axis; "catering", "lunch" another; anything else
# falls on a third (a zero vector has no cosine distance).
AXES = {"cloud hosting": 0, "aws": 0, "ec2": 0, "catering": 1, "lunch": 1}
OTHER = 1023


def fake_vector(t: str) -> list[float]:
    low = t.lower()
    hits = {axis for word, axis in AXES.items() if word in low} or {OTHER}
    v = [0.0] * 1024
    for axis in hits:
        v[axis] = 1 / math.sqrt(len(hits))
    return v


class FakeParser:
    """The injected smart-mode parser (R42): returns a fixed result and records calls."""

    def __init__(self, result: ParsedQuery | Exception | None) -> None:
        self.result = result
        self.calls: list[tuple[str, date]] = []

    async def __call__(self, q: str, today: date) -> ParsedQuery | None:
        self.calls.append((q, today))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def parsed_query(**kw: Any) -> ParsedQuery:
    return ParsedQuery(**(dict.fromkeys(ParsedQuery.model_fields) | kw))


class FakeEmbedder:
    def __init__(self) -> None:
        self.calls = 0
        self.inputs: list[str] = []
        self.down = False

    async def __call__(
        self, inputs: Sequence[str], timeout: float | None = None
    ) -> list[list[float]]:
        self.calls += 1
        self.inputs += inputs
        if self.down:
            raise TransientError("embed_unavailable")
        return [fake_vector(t) for t in inputs]


@pytest.fixture
def fake_embedder(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    f = FakeEmbedder()
    monkeypatch.setattr(embed_client, "post_embed", f)
    return f


# number, supplier, date, total, currency, line description
SEED = [
    ("INV-1001", "Acme Corp", date(2026, 3, 5), "250", "EUR", "Consulting services"),
    ("INV-2002", "Globex Ltd", date(2026, 3, 20), "120", "USD", "AWS EC2 compute"),
    ("INV-3003", "Delicious Catering", date(2026, 4, 2), "80", "EUR", "Team lunch"),
    ("INV-4004", "Acme Corp", date(2026, 3, 10), "50", "EUR", "Consulting services"),
]


async def add_invoice(
    s: AsyncSession, number: str, supplier: str, d: date, total: str, cur: str, line: str
) -> Invoice:
    f = File(sha256=uuid4().hex, original_name="x.pdf", size_bytes=1, blob_prefix="p")
    s.add(f)
    await s.flush()
    doc = Document(file_id=f.id, page_from=1, page_to=1)
    s.add(doc)
    await s.flush()
    inv = Invoice(
        document_id=doc.id,
        invoice_number=number,
        number_norm=normalize_number(number),
        supplier_name=supplier,
        supplier_norm=normalize_supplier(supplier),
        customer_name="Initech",
        invoice_date=d,
        total=Decimal(total),
        currency=cur,
    )
    s.add(inv)
    await s.flush()
    s.add(LineItem(invoice_id=inv.id, position=1, description=line))
    await s.flush()
    return inv


async def seed(s: AsyncSession) -> dict[str, UUID]:
    ids = {}
    for row in SEED:
        inv = await add_invoice(s, *row)
        await index_invoice(inv.id, s)
        ids[row[0]] = inv.id
    return ids


def run(
    url: str, body: Callable[[AsyncSession, dict[str, UUID]], Awaitable[None]], sql: list[str]
) -> None:
    async def go() -> None:
        engine = create_async_engine(url)
        event.listen(
            engine.sync_engine,
            "before_cursor_execute",
            lambda _c, _cur, statement, *_: sql.append(statement),
        )
        try:
            async with AsyncSession(engine) as s, s.begin():
                ids = await seed(s)
                sql.clear()
                await body(s, ids)
                await s.rollback()
        finally:
            await engine.dispose()

    asyncio.run(go())


@pytest.fixture
def go(app_url: str, migrated: None, fake_embedder: FakeEmbedder) -> Iterator[Any]:
    sql: list[str] = []
    yield lambda body: run(app_url, body, sql), sql


def numbers(r: dict[str, Any]) -> list[str]:
    return [i["invoice_number"] for i in r["items"]]


def test_exact_invoice_number_is_first(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="INV-1001"))
        assert (r["items"][0]["invoice_number"], r["items"][0]["matched"]) == (
            "INV-1001",
            "exact_id",
        )
        assert numbers(r).count("INV-1001") == 1  # not repeated by the fused legs

    runner(body)


def test_identifier_without_punctuation_still_matches(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="inv1001"))
        assert r["items"][0]["invoice_number"] == "INV-1001"
        for mode in ("keyword", "semantic"):
            r = await search(s, SearchParams(q="INV-1001", mode=mode))
            assert (r["items"][0]["invoice_number"], r["items"][0]["matched"]) == (
                "INV-1001",
                "exact_id",
            )

    runner(body)


def test_meaning_based_match(go: Any) -> None:
    # INV-2002 has a line "AWS EC2 compute"; no invoice contains the words "cloud hosting".
    runner, sql = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="cloud hosting", mode="semantic"))
        assert r["items"][0]["invoice_number"] == "INV-2002"
        assert r["items"][0]["matched"] == "semantic"
        assert not any("<@>" in q for q in sql)  # semantic never runs BM25
        assert any("hnsw.ef_search = 100" in q for q in sql)

    runner(body)


def test_keyword_mode_never_embeds(go: Any, fake_embedder: FakeEmbedder) -> None:
    runner, sql = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        fake_embedder.calls = 0  # seeding embedded the documents; count only the search
        r = await search(s, SearchParams(q="Acme", mode="keyword"))
        assert fake_embedder.calls == 0
        assert not any("<=>" in q for q in sql)
        assert {"INV-1001", "INV-4004"} <= set(numbers(r))
        assert {i["matched"] for i in r["items"]} == {"keyword"}

    runner(body)


def test_query_is_embedded_with_instruction(go: Any, fake_embedder: FakeEmbedder) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        fake_embedder.inputs.clear()
        await search(s, SearchParams(q="cloud hosting"))
        assert fake_embedder.inputs == [QUERY_INSTRUCTION + "cloud hosting"]

    runner(body)


def test_hybrid_fuses_both_legs(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="catering"))
        assert (r["items"][0]["invoice_number"], r["items"][0]["matched"]) == ("INV-3003", "both")

    runner(body)


def test_trigram_leg_finds_near_identifier(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, ids: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="INV-1002", mode="keyword"))  # similarity 0.6
        assert "INV-1001" in numbers(r)
        assert "exact_id" not in {i["matched"] for i in r["items"]}
        # the leg itself, not BM25 matching the "inv" token
        assert await _trigram(s, [], "INV1002", "") == [ids["INV-1001"]]
        assert ids["INV-3003"] in await _trigram(s, [], "", "delicious catring")
        assert await _trigram(s, [], "INV9999", "") == []

    runner(body)


def test_filters(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(
            s,
            SearchParams(
                date_from=date(2026, 3, 1), date_to=date(2026, 3, 31), min_total=Decimal("100")
            ),
        )
        assert all(
            date(2026, 3, 1) <= date.fromisoformat(i["invoice_date"]) <= date(2026, 3, 31)
            and Decimal(i["total"]) >= 100
            for i in r["items"]
        )
        assert r["total"] == 2

    runner(body)


def test_filters_apply_to_every_leg(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(s, SearchParams(q="INV-1001", currency="USD"))  # INV-1001 is EUR
        assert "INV-1001" not in numbers(r)
        r = await search(s, SearchParams(q="consulting", supplier="ACME corp."))
        assert set(numbers(r)) == {"INV-1001", "INV-4004"}
        r = await search(s, SearchParams(q="consulting", status="approved", max_total=Decimal(1)))
        assert r == {"items": [], "total": 0, "parsed": None}

    runner(body)


def test_every_hit_is_a_full_invoice_summary(go: Any) -> None:
    """Contracts §8: hits are InvoiceSummary & {matched}. The review UI reads issue_counts, file_id
    and created_at on every row; their absence crashed the search page (UI milestone C1)."""
    runner, _ = go

    async def body(s: AsyncSession, ids: dict[str, UUID]) -> None:
        s.add_all(
            [
                ValidationIssue(
                    invoice_id=ids["INV-1001"],
                    code="totals_mismatch",
                    severity="warning",
                    field="total",
                    message="m",
                ),
                ValidationIssue(
                    invoice_id=ids["INV-1001"],
                    code="missing_field",
                    severity="error",
                    field="tax",
                    message="m",
                ),
                ValidationIssue(
                    invoice_id=ids["INV-1001"],
                    code="low_confidence",
                    severity="warning",
                    field="total",
                    message="m",
                    resolved_at=func.now(),
                ),
            ]
        )
        await s.flush()
        file_id = await s.scalar(
            select(Document.file_id)
            .join(Invoice, Invoice.document_id == Document.id)
            .where(Invoice.id == ids["INV-1001"])
        )
        keys = {
            "id",
            "invoice_number",
            "invoice_date",
            "supplier_name",
            "total",
            "currency",
            "review_status",
            "needs_review",
            "issue_counts",
            "file_id",
            "created_at",
            "version",
            "matched",
        }
        for p in (
            SearchParams(q="INV-1001"),
            SearchParams(q="consulting", mode="keyword"),
            SearchParams(q="hosting"),
            SearchParams(supplier="Acme"),
        ):
            r = await search(s, p)
            assert r["items"], p
            for hit in r["items"]:
                assert keys <= hit.keys(), (p, keys - hit.keys())
            hit = (
                next(h for h in r["items"] if h["invoice_number"] == "INV-1001")
                if p.q != "hosting"
                else r["items"][0]
            )
            if hit["invoice_number"] == "INV-1001":
                assert hit["issue_counts"] == {
                    "error": 1,
                    "warning": 1,
                    "info": 0,
                }  # resolved ones do not count
                assert hit["file_id"] == str(file_id)
                assert isinstance(hit["created_at"], str)

    runner(body)


def test_injection_looking_query_is_data(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, ids: dict[str, UUID]) -> None:
        for mode in ("hybrid", "keyword", "semantic"):
            for q in ("'; DROP TABLE invoices; --", "%' OR 1=1 --", "a\\' ) ; SELECT 1 --"):
                await search(s, SearchParams(q=q, mode=mode, supplier="%_' OR '1'='1"))
        assert await s.scalar(select(Invoice.id).where(Invoice.id == ids["INV-1001"]))

    runner(body)


def test_hybrid_survives_embed_outage(go: Any, fake_embedder: FakeEmbedder) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        fake_embedder.down = True
        r = await search(s, SearchParams(q="catering"))
        assert numbers(r)[0] == "INV-3003"
        with pytest.raises(TransientError):
            await search(s, SearchParams(q="catering", mode="semantic"))

    runner(body)


def test_pagination(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        full = await search(s, SearchParams(q="acme consulting", mode="keyword"))
        page = await search(s, SearchParams(q="acme consulting", mode="keyword", limit=1, offset=1))
        assert page["total"] == full["total"] and numbers(page) == numbers(full)[1:2]

    runner(body)


def test_smart_mode_applies_parsed_filters(go: Any) -> None:
    runner, _ = go
    parse = FakeParser(
        parsed_query(
            semantic_query="catering",
            date_from=date(2026, 4, 1),
            date_to=date(2026, 4, 30),
            currency="eur",
        )
    )

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        r = await search(
            s,
            SearchParams(q="catering in april", mode="smart"),
            parse=parse,
            today=date(2026, 12, 13),
        )
        assert numbers(r) == ["INV-3003"]
        assert r["parsed"].currency == "EUR"  # validated before use
        assert parse.calls == [("catering in april", date(2026, 12, 13))]

    runner(body)


def test_smart_mode_falls_back(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        for parse in (FakeParser(TransientError("llm_unavailable")), FakeParser(None), None):
            r = await search(s, SearchParams(q="catering", mode="smart"), parse=parse)
            assert r["parsed"] is None and numbers(r)[0] == "INV-3003"
        # a parsed value SearchParams rejects (control character): the parse is ignored
        bad = FakeParser(parsed_query(semantic_query="catering", supplier="a\x00b"))
        r = await search(s, SearchParams(q="catering", mode="smart"), parse=bad)
        assert r["parsed"] is None and numbers(r)[0] == "INV-3003"

    runner(body)


def test_smart_mode_keeps_exact_id_of_original_query(go: Any) -> None:
    runner, _ = go

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        for rewritten in ("consulting", None):  # rewritten, or dropped to filters only
            parse = FakeParser(parsed_query(semantic_query=rewritten, currency="EUR"))
            r = await search(s, SearchParams(q="INV-1001", mode="smart"), parse=parse)
            assert (r["items"][0]["invoice_number"], r["items"][0]["matched"]) == (
                "INV-1001",
                "exact_id",
            )
            assert numbers(r).count("INV-1001") == 1
        # filters-only listing pages over [exact..., rest...]
        parse = FakeParser(parsed_query(currency="EUR"))
        p = SearchParams(q="INV-1001", mode="smart", limit=1)
        first = await search(s, p, parse=parse)
        second = await search(s, p.model_copy(update={"offset": 1}), parse=parse)
        assert numbers(first) == ["INV-1001"] and numbers(second) != ["INV-1001"]
        assert first["total"] == second["total"] >= 3

    runner(body)


def test_smart_merge_nulls_inverted_ranges(go: Any) -> None:
    runner, _ = go
    # request says from 2026-04-01; the parse says to 2026-03-31: inverted after the merge
    parse = FakeParser(parsed_query(semantic_query="catering", date_to=date(2026, 3, 31)))

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        p = SearchParams(q="x", mode="smart", date_from=date(2026, 4, 1), min_total=Decimal(10))
        r = await search(s, p, parse=parse)
        assert numbers(r)[0] == "INV-3003"  # dated 2026-04-02: the date pair was dropped

    runner(body)


def test_index_invoice(
    go: Any, fake_embedder: FakeEmbedder, caplog: pytest.LogCaptureFixture
) -> None:
    runner, _ = go

    async def body(s: AsyncSession, ids: dict[str, UUID]) -> None:
        inv = await s.get(Invoice, ids["INV-2002"])
        assert inv is not None
        doc = await s.get(Document, inv.document_id)
        assert doc is not None
        page_text = "SECRETWORD " + "x" * 3000
        s.add(
            Page(
                file_id=doc.file_id,
                page_no=1,
                source="text_layer",
                lines=[{"id": "p1l1", "text": page_text, "bbox": [0, 0, 1, 1], "spans": []}],
            )
        )
        await s.flush()
        await index_invoice(inv.id, s)
        await s.refresh(inv)
        st = inv.search_text or ""
        for part in ("Globex Ltd", "Initech", "INV-2002", "AWS EC2 compute", "SECRETWORD"):
            assert part in st
        assert st.endswith(page_text[:2000])
        assert inv.embedding_model == "Qwen/Qwen3-Embedding-0.6B"
        assert (
            await s.scalar(select(func.vector_dims(Invoice.embedding)).where(Invoice.id == inv.id))
            == 1024
        )

        calls = fake_embedder.calls
        await index_invoice(inv.id, s)  # unchanged: idempotent, no second embedding
        assert fake_embedder.calls == calls

        fake_embedder.down = True
        line = await s.scalar(select(LineItem).where(LineItem.invoice_id == inv.id))
        assert line is not None
        line.description = "SECRETLINE"
        await s.flush()
        with caplog.at_level(logging.INFO):
            await index_invoice(inv.id, s)  # tolerated: text stored, embedding cleared
        await s.refresh(inv)
        assert "SECRETLINE" in (inv.search_text or "")
        assert inv.embedding is None and inv.embedding_model is None
        logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
        assert "embed_unavailable" in logged
        assert "SECRET" not in logged and "Globex" not in logged

    runner(body)


@pytest.fixture
def api(app_url: str, migrated: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", app_url)
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()
    app = FastAPI()
    app.include_router(search_api.router)
    me = Me(id=uuid4(), email="viewer@example.test", role="viewer")  # fresh rate-limit key
    app.dependency_overrides[search_api.viewer] = lambda: me
    with TestClient(app) as c:
        yield c
    get_settings.cache_clear()
    get_sessionmaker.cache_clear()


def test_route(api: TestClient, fake_embedder: FakeEmbedder) -> None:
    r = api.get("/search", params={"q": "'; DROP TABLE invoices; --", "limit": 5})
    assert r.status_code == 200
    assert set(r.json()) == {"items", "total", "parsed"}
    assert api.get("/search", params={"limit": 101}).status_code == 422
    assert api.get("/search", params={"mode": "nope"}).status_code == 422
    for bad in ("a\x00b", "a\nb", "a\x7fb"):
        assert api.get("/search", params={"q": bad}).status_code == 422
        assert api.get("/search", params={"supplier": bad}).status_code == 422
    fake_embedder.down = True
    assert api.get("/search", params={"q": "x", "mode": "semantic"}).status_code == 503
    assert isinstance(api.app, FastAPI)
    api.app.dependency_overrides.clear()  # the real viewer dependency: no caller, no results
    assert api.get("/search", params={"q": "x"}).status_code == 401


def test_route_smart_uses_injected_parser_and_limit(
    api: TestClient, fake_embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real parser is the worker round trip (test_smart_search.py); here it is injected.
    assert isinstance(api.app, FastAPI)
    api.app.dependency_overrides[search_api.get_query_parser] = lambda: FakeParser(None)
    r = api.get("/search", params={"q": "catering", "mode": "smart"})
    assert r.status_code == 200 and r.json()["parsed"] is None and "smart_limited" not in r.json()

    parse = FakeParser(parsed_query(semantic_query="catering", currency="EUR"))
    api.app.dependency_overrides[search_api.get_query_parser] = lambda: parse
    monkeypatch.setattr(search_api, "SMART_LIMIT", 2)  # the call above used one
    r = api.get("/search", params={"q": "catering please", "mode": "smart"})
    assert r.json()["parsed"]["currency"] == "EUR" and parse.calls[0][0] == "catering please"
    r = api.get("/search", params={"q": "catering", "mode": "smart"})
    assert r.status_code == 200 and r.json()["smart_limited"] is True
    assert r.json()["parsed"] is None and len(parse.calls) == 1  # limited: parser not called
    r = api.get("/search", params={"q": "catering"})  # other modes are not limited
    assert "smart_limited" not in r.json()


def test_pagination_is_stable_across_transactions(
    app_url: str, migrated: None, fake_embedder: FakeEmbedder, owner_conn: Connection
) -> None:
    """30 committed invoices that tie in every leg: pages from separate transactions must not
    overlap or skip (the id tiebreak). Committed, so cleaned up as the owner afterwards."""
    word = f"tiebreak{uuid4().hex[:8]}"
    files: list[UUID] = []

    async def go() -> list[list[str]]:
        engine = create_async_engine(app_url)
        try:
            async with AsyncSession(engine) as s, s.begin():
                for n in range(30):
                    inv = await add_invoice(
                        s, f"TB-{n}", "Tie Co", date(2026, 5, 1), "1", "EUR", word
                    )
                    files.append((await s.get_one(Document, inv.document_id)).file_id)
                    await index_invoice(inv.id, s)
            pages = []
            for offset in (0, 10, 20, 30):
                async with AsyncSession(engine) as s, s.begin():
                    r = await search(s, SearchParams(q=word, limit=10, offset=offset))
                    pages.append([i["id"] for i in r["items"]])
            async with AsyncSession(engine) as s, s.begin():
                pages.append(
                    [i["id"] for i in (await search(s, SearchParams(q=word, limit=100)))["items"]]
                )
            return pages
        finally:
            await engine.dispose()

    try:
        *pages, full = asyncio.run(go())
        joined = [i for page in pages for i in page]
        assert joined == full[: len(joined)] and len(set(joined)) == len(joined)
        assert len(full) >= 30 and len(joined) == min(len(full), 40)
    finally:
        if files:
            owner_conn.execute(text("DELETE FROM files WHERE id = ANY(:ids)"), {"ids": files})


def test_no_statement_formats_user_text(go: Any) -> None:
    runner, sql = go
    marker = "zqxj'marker"

    async def body(s: AsyncSession, _: dict[str, UUID]) -> None:
        await search(s, SearchParams(q=marker, supplier=marker, currency="EUR"))
        assert sql and not any("zqxj" in q for q in sql)
        await s.execute(text("SELECT 1"))

    runner(body)
