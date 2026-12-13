"""Search pieces without a database: query validation, fusion, search text, the TEI client."""

import asyncio
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from pydantic import ValidationError

from docintel.ai.schema import ParsedQuery
from docintel.clients import embed as embed_client
from docintel.errors import PermanentError, TransientError
from docintel.search.embed import QUERY_INSTRUCTION, build_search_text, embed
from docintel.search.query import SearchParams, _merge, fuse
from docintel.search.smart import parse_query
from tests.fakes import FakeLLM


def _parsed(**kw: Any) -> ParsedQuery:
    base: dict[str, Any] = dict.fromkeys(ParsedQuery.model_fields)
    return ParsedQuery(**(base | kw))


def test_smart_query_validation() -> None:
    llm = FakeLLM(
        {
            "query": _parsed(
                semantic_query="catering",
                date_from=date(2026, 9, 30),
                date_to=date(2026, 7, 1),
                min_total=Decimal("500"),
            )
        }
    )
    p = asyncio.run(parse_query("catering over 500 last quarter", llm, date(2026, 12, 13)))
    assert (p.date_from, p.date_to, p.min_total) == (None, None, Decimal("500"))
    assert p.semantic_query == "catering"
    assert llm.calls[0]["stage"] == "query"
    assert str(llm.calls[0]["text"]).splitlines()[0] == "today: 2026-12-13"


def test_smart_query_validation_amounts_currency_blanks() -> None:
    raw = _parsed(
        semantic_query="  ",
        supplier=" Acme ",
        min_total=Decimal(900),
        max_total=Decimal(100),
        currency="euro",
        date_from=date(2026, 1, 1),
    )
    p = asyncio.run(parse_query("q", FakeLLM({"query": raw}), date(2026, 12, 13)))
    assert (p.min_total, p.max_total, p.currency) == (None, None, None)
    assert (p.semantic_query, p.supplier, p.date_from) == (None, "Acme", date(2026, 1, 1))
    p = asyncio.run(
        parse_query("q", FakeLLM({"query": _parsed(currency="usd")}), date(2026, 12, 13))
    )
    assert p.currency == "USD"


def test_fuse_rrf() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    out = fuse([("keyword", [a, b]), ("semantic", [b, c]), ("keyword", [c])])
    # b: 1/62 + 1/61; c: 1/62 + 1/61 (semantic rank 2 + trigram rank 1); a: 1/61
    assert [i for i, _ in out][2] == a
    assert dict(out) == {a: "keyword", b: "both", c: "both"}


def test_search_params_bounds() -> None:
    with pytest.raises(ValidationError):
        SearchParams(limit=101)
    with pytest.raises(ValidationError):
        SearchParams(offset=-1)
    with pytest.raises(ValidationError):
        SearchParams(status="whatever")
    assert SearchParams(limit=100).limit == 100


def test_build_search_text() -> None:
    inv = SimpleNamespace(supplier_name="Acme", customer_name=None, invoice_number="INV-1")
    lines = [SimpleNamespace(description="Widgets"), SimpleNamespace(description=None)]
    page = "p" * 2500
    assert build_search_text(inv, lines, page) == "Acme\nINV-1\nWidgets\n" + "p" * 2000


def test_embed_prefixes_queries_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake(inputs: list[str], timeout: float | None = None) -> list[list[float]]:
        seen.extend(inputs)
        return [[0.0] * 1024 for _ in inputs]

    monkeypatch.setattr(embed_client, "post_embed", fake)
    asyncio.run(embed(["cloud"], "query"))
    asyncio.run(embed(["doc"], "doc"))
    assert seen == [QUERY_INSTRUCTION + "cloud", "doc"]
    assert QUERY_INSTRUCTION == (
        "Instruct: Given a search query about invoices, retrieve the matching invoices\nQuery: "
    )


def _client_with(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[dict[str, Any]]:
    bodies: list[dict[str, Any]] = []

    def wrapped(req: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(req.content))
        return handler(req)  # type: ignore[no-any-return]

    client = httpx2.AsyncClient(base_url="http://embed", transport=httpx2.MockTransport(wrapped))
    monkeypatch.setattr(embed_client, "_client", lambda: client)
    return bodies


def test_tei_client_batches_and_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies = _client_with(
        monkeypatch,
        lambda req: httpx2.Response(
            200, json=[[0.1] * 1024] * len(json.loads(req.content)["inputs"])
        ),
    )
    out = asyncio.run(embed_client.post_embed([str(i) for i in range(40)]))
    assert len(out) == 40 and [len(b["inputs"]) for b in bodies] == [32, 8]
    assert bodies[0]["normalize"] is True and bodies[0]["truncate"] is True


@pytest.mark.parametrize(
    ("response", "error", "code"),
    [
        (httpx2.Response(503), TransientError, "embed_unavailable"),
        (httpx2.Response(429), TransientError, "embed_unavailable"),
        (httpx2.Response(413), PermanentError, "embed_bad_request"),
        (httpx2.Response(200, json=[[0.1] * 3]), PermanentError, "embed_bad_response"),
    ],
)
def test_tei_client_errors(
    monkeypatch: pytest.MonkeyPatch,
    response: httpx2.Response,
    error: type[TransientError] | type[PermanentError],
    code: str,
) -> None:
    _client_with(monkeypatch, lambda _: response)
    with pytest.raises(error) as e:
        asyncio.run(embed_client.post_embed(["x"]))
    assert isinstance(e.value, TransientError | PermanentError) and e.value.code == code


def test_tei_client_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=req)

    _client_with(monkeypatch, boom)
    with pytest.raises(TransientError):
        asyncio.run(embed_client.post_embed(["x"]))


def test_fuse_ties_break_on_id() -> None:
    a, b = sorted((uuid4(), uuid4()), key=str)
    for legs in ([("keyword", [b]), ("semantic", [a])], [("semantic", [a]), ("keyword", [b])]):
        assert [i for i, _ in fuse(legs)] == [a, b]  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", ["a\x00b", "a\nb", "a\tb", "a\x7fb"])
def test_search_params_reject_control_characters(bad: str) -> None:
    with pytest.raises(ValidationError):
        SearchParams(q=bad)
    with pytest.raises(ValidationError):
        SearchParams(supplier=bad)
    assert SearchParams(q="naïve café €5").q == "naïve café €5"


def test_merge_request_wins_and_inverted_pairs_drop() -> None:
    p = SearchParams(q="x", mode="smart", min_total=Decimal(900), currency="usd")
    m = _merge(p, _parsed(semantic_query="cat", max_total=Decimal(100), currency="EUR"))
    assert (m.mode, m.q, m.currency) == ("hybrid", "cat", "usd")
    assert (m.min_total, m.max_total) == (None, None)
    assert _merge(p, None).q == "x"
    with pytest.raises(ValidationError):  # parsed values meet SearchParams' rules too
        _merge(p, _parsed(supplier="a\x00b"))
