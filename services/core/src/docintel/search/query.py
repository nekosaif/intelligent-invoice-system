"""Hybrid search (spec §10). An exact identifier hit ranks first; the rest is reciprocal rank
fusion (k = 60) of BM25 top 50, vector top 50 and a trigram leg on number_norm/supplier_norm.
Every filter is in each leg's WHERE. User text only ever travels as bound parameters."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import ColumnElement, Float, Select, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.ai.schema import ParsedQuery
from docintel.db.models import Document, Invoice, ValidationIssue
from docintel.errors import PermanentError, TransientError
from docintel.money import to_wire
from docintel.pipeline.ground import normalize_number, normalize_supplier
from docintel.search.embed import embed
from docintel.search.smart import validate

log = logging.getLogger(__name__)

RRF_K = 60
LEG_LIMIT = 50
BM25_INDEX = "ix_invoices_bm25"
SMART_TIMEOUT_S = 20  # past this, smart mode falls back to plain hybrid
Leg = Literal["keyword", "semantic"]
# Smart mode's parser (R42: the api never calls the LLM itself; the worker answers, Task 21).
# None means "no parse": smart mode runs as plain hybrid.
QueryParser = Callable[[str, date], Awaitable[ParsedQuery | None]]
Matched = Literal["exact_id", "keyword", "semantic", "both"]


class SearchParams(BaseModel):
    q: str | None = Field(None, max_length=500)
    mode: Literal["hybrid", "keyword", "semantic", "smart"] = "hybrid"
    supplier: str | None = Field(None, max_length=300)
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None
    currency: str | None = Field(None, pattern=r"^[A-Za-z]{3}$")
    status: Literal["auto_approved", "needs_review", "approved", "rejected"] | None = None
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)

    @field_validator("q", "supplier")
    @classmethod
    def _no_controls(cls, v: str | None) -> str | None:
        if v is not None and any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("control characters are not allowed")
        return v


def _open(severity: str) -> Any:
    return (
        select(func.count())
        .where(
            ValidationIssue.invoice_id == Invoice.id,
            ValidationIssue.severity == severity,
            ValidationIssue.resolved_at.is_(None),
        )
        .scalar_subquery()
        .label(severity)
    )


# Every hit is a full InvoiceSummary plus `matched` (contracts §8): the review UI shows issue counts
# and links by file. Correlated subqueries keep each leg's FROM clause on `invoices` alone.
_COLUMNS = (
    Invoice.id,
    Invoice.document_id,
    Invoice.document_type,
    Invoice.invoice_number,
    Invoice.invoice_date,
    Invoice.supplier_name,
    Invoice.customer_name,
    Invoice.total,
    Invoice.currency,
    Invoice.review_status,
    Invoice.needs_review,
    Invoice.version,  # contracts §9: hits can be approved with If-Match
    Invoice.created_at,
    select(Document.file_id)
    .where(Document.id == Invoice.document_id)
    .scalar_subquery()
    .label("file_id"),
    _open("error"),
    _open("warning"),
    _open("info"),
)


def _filters(p: SearchParams) -> list[ColumnElement[bool]]:
    f: list[ColumnElement[bool]] = []
    if p.supplier and (s := normalize_supplier(p.supplier)):
        f.append(Invoice.supplier_norm.contains(s, autoescape=True))
    if p.date_from:
        f.append(Invoice.invoice_date >= p.date_from)
    if p.date_to:
        f.append(Invoice.invoice_date <= p.date_to)
    if p.min_total is not None:
        f.append(Invoice.total >= p.min_total)
    if p.max_total is not None:
        f.append(Invoice.total <= p.max_total)
    if p.currency:
        f.append(Invoice.currency == p.currency.upper())
    if p.status:
        f.append(Invoice.review_status == p.status)
    return f


def fuse(legs: Sequence[tuple[Leg, Sequence[UUID]]]) -> list[tuple[UUID, Matched]]:
    """Reciprocal rank fusion: score = sum of 1 / (RRF_K + rank) over the legs."""
    score: dict[UUID, float] = defaultdict(float)
    kinds: dict[UUID, set[Leg]] = defaultdict(set)
    for kind, ids in legs:
        for rank, i in enumerate(ids, 1):
            score[i] += 1 / (RRF_K + rank)
            kinds[i].add(kind)
    ranked = sorted(score, key=lambda i: (-score[i], str(i)))  # ties: stable pages
    return [(i, "both" if len(kinds[i]) > 1 else next(iter(kinds[i]))) for i in ranked]


def _item(row: Any, matched: Matched | None) -> dict[str, Any]:
    d = dict(row._mapping)
    d["id"], d["document_id"], d["file_id"] = str(d["id"]), str(d["document_id"]), str(d["file_id"])
    d["created_at"] = d["created_at"].isoformat()
    d["issue_counts"] = {k: d.pop(k) for k in ("error", "warning", "info")}
    d["invoice_date"] = d["invoice_date"] and d["invoice_date"].isoformat()
    d["total"] = to_wire(d["total"])  # R46: one money wire format
    d["matched"] = matched
    return d


async def _ids(session: AsyncSession, stmt: Select[UUID]) -> list[UUID]:
    return list((await session.scalars(stmt)).all())


def _merge(p: SearchParams, parsed: ParsedQuery | None) -> SearchParams:
    """Smart mode runs as hybrid; filters the request set explicitly win over parsed ones.
    A range that the merge leaves inverted is dropped as a pair."""
    upd: dict[str, Any] = {"mode": "hybrid"}
    if parsed:
        upd["q"] = parsed.semantic_query
        for k in ("supplier", "date_from", "date_to", "min_total", "max_total", "currency"):
            if getattr(p, k) is None:
                upd[k] = getattr(parsed, k)
    m = p.model_copy(update=upd)
    if m.date_from and m.date_to and m.date_from > m.date_to:
        m = m.model_copy(update={"date_from": None, "date_to": None})
    if m.min_total is not None and m.max_total is not None and m.min_total > m.max_total:
        m = m.model_copy(update={"min_total": None, "max_total": None})
    return SearchParams.model_validate(m.model_dump())  # parsed values meet the same rules


async def search(
    session: AsyncSession,
    p: SearchParams,
    *,
    parse: QueryParser | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    original_q = (p.q or "").strip()
    parsed: ParsedQuery | None = None
    if p.mode == "smart":
        if parse is not None and original_q:
            try:
                async with asyncio.timeout(SMART_TIMEOUT_S):
                    raw = await parse(original_q, today or date.today())
                parsed = validate(raw) if raw is not None else None
            except Exception as e:  # any parser failure: plain hybrid, never a 500
                log.warning("smart query parse failed", extra={"error": type(e).__name__})
        try:
            p = _merge(p, parsed)
        except ValidationError:  # a parsed value breaks a SearchParams rule: ignore the parse
            log.warning("smart query parse rejected", extra={"error": "ValidationError"})
            parsed, p = None, _merge(p, None)

    f = _filters(p)
    q = (p.q or "").strip()
    # Embed first: no DB connection is held while TEI answers.
    vec: list[float] | None = None
    if q and p.mode != "keyword":
        try:
            [vec] = await embed([q], "query")
        except (TransientError, PermanentError) as e:
            if p.mode == "semantic":
                raise
            log.warning("query embedding failed", extra={"error": e.code})  # keyword legs only

    # An exact identifier ranks first in every mode, judged on the query as typed (a smart
    # parse may rewrite or drop it).
    exact: list[UUID] = []
    if number := normalize_number(original_q):
        exact = await _ids(
            session,
            select(Invoice.id)
            .where(*f, Invoice.number_norm == number)
            .order_by(Invoice.invoice_date.desc().nulls_last(), Invoice.id)
            .limit(LEG_LIMIT),
        )

    if not q:  # filters only: a listing, newest first, after any exact hit
        rest = [*f, Invoice.id.not_in(exact)] if exact else f
        count = await session.scalar(select(func.count()).select_from(Invoice).where(*rest))
        head = exact[p.offset : p.offset + p.limit]
        found = await _rows(session, head)
        items = [_item(found[i], "exact_id") for i in head if i in found]
        if (room := p.limit - len(head)) > 0:
            rows = await session.execute(
                select(*_COLUMNS)
                .where(*rest)
                .order_by(Invoice.invoice_date.desc().nulls_last(), Invoice.id.desc())
                .limit(room)
                .offset(max(0, p.offset - len(exact)))
            )
            items += [_item(r, None) for r in rows]
        return {"items": items, "total": len(exact) + (count or 0), "parsed": parsed}

    legs: list[tuple[Leg, Sequence[UUID]]] = []
    if p.mode != "semantic":
        # <@> is negative for a match and 0 otherwise; ascending is best first.
        bm25 = Invoice.search_text.op("<@>", return_type=Float)(func.to_bm25query(q, BM25_INDEX))
        stmt = select(Invoice.id).where(*f, bm25 < 0).order_by(bm25, Invoice.id).limit(LEG_LIMIT)
        legs.append(("keyword", await _ids(session, stmt)))
        legs.append(
            ("keyword", await _trigram(session, f, normalize_number(q), normalize_supplier(q)))
        )
    if vec is not None:
        await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
        # Filtered HNSW scans keep going until LEG_LIMIT rows pass the WHERE.
        await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
        dist = Invoice.embedding.cosine_distance(vec)
        stmt = (
            select(Invoice.id)
            .where(*f, Invoice.embedding.is_not(None))
            .order_by(dist, Invoice.id)  # incremental sort on top of the HNSW scan
            .limit(LEG_LIMIT)
        )
        legs.append(("semantic", await _ids(session, stmt)))

    seen = set(exact)
    ranked: list[tuple[UUID, Matched]] = [(i, "exact_id") for i in exact]
    ranked += [(i, m) for i, m in fuse(legs) if i not in seen]
    page = ranked[p.offset : p.offset + p.limit]
    found = await _rows(session, [i for i, _ in page])
    # An id erased since its leg ran is skipped.
    items = [_item(found[i], m) for i, m in page if i in found]
    return {"items": items, "total": len(ranked), "parsed": parsed}


async def _rows(session: AsyncSession, ids: Sequence[UUID]) -> dict[UUID, Any]:
    if not ids:
        return {}
    return {r.id: r for r in await session.execute(select(*_COLUMNS).where(Invoice.id.in_(ids)))}


async def _trigram(
    session: AsyncSession, f: list[ColumnElement[bool]], number: str, supplier: str
) -> list[UUID]:
    """Near-identifier leg: trigram similarity >= 0.6 on number_norm or supplier_norm. `%`
    uses the GIN trigram indexes at the threshold set here."""
    sims, hits = [], []
    for col, v in ((Invoice.number_norm, number), (Invoice.supplier_norm, supplier)):
        if v:
            sims.append(func.coalesce(func.similarity(col, v), 0))
            hits.append(col.op("%")(v))
    if not sims:
        return []
    await session.execute(text("SET LOCAL pg_trgm.similarity_threshold = 0.6"))
    best = func.greatest(*sims)
    return await _ids(
        session,
        select(Invoice.id).where(*f, or_(*hits)).order_by(best.desc(), Invoice.id).limit(LEG_LIMIT),
    )
