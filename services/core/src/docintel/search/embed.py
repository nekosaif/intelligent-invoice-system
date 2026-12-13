"""Embeddings and the per-invoice search document (spec §10)."""

import logging
from collections.abc import Sequence
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.clients import embed as client
from docintel.db.models import Document, Invoice, LineItem, Page
from docintel.db.session import session_scope
from docintel.errors import PermanentError, TransientError

log = logging.getLogger(__name__)

# Qwen3-Embedding is instruction-aware: queries carry this prefix, documents are embedded bare.
QUERY_INSTRUCTION = (
    "Instruct: Given a search query about invoices, retrieve the matching invoices\nQuery: "
)
FIRST_PAGE_CHARS = 2000
QUERY_TIMEOUT_S = 5.0  # a search waits this long for TEI before dropping the vector leg


async def embed(texts: Sequence[str], kind: Literal["query", "doc"]) -> list[list[float]]:
    if kind == "query":
        return await client.post_embed(
            [QUERY_INSTRUCTION + t for t in texts], timeout=QUERY_TIMEOUT_S
        )
    return await client.post_embed(texts)


class _Head(Protocol):
    supplier_name: str | None
    customer_name: str | None
    invoice_number: str | None


class _Line(Protocol):
    description: str | None


def build_search_text(inv: _Head, lines: Sequence[_Line], first_page_text: str) -> str:
    parts = [
        inv.supplier_name,
        inv.customer_name,
        inv.invoice_number,
        *(ln.description for ln in lines),
        first_page_text[:FIRST_PAGE_CHARS],
    ]
    return "\n".join(p for p in parts if p)


async def index_invoice(invoice_id: UUID, session: AsyncSession | None = None) -> bool:
    """Set search_text, embedding and embedding_model. Idempotent: an unchanged text with a
    current embedding is not embedded again. An embedding failure keeps the text (BM25 and
    trigram still work), leaves the embedding null and returns False, so the caller retries
    (I12: the index stage fails transiently) or `docintel.cli reindex` catches up later."""
    if session is None:
        async with session_scope() as s:
            return await index_invoice(invoice_id, s)
    inv = await session.get(Invoice, invoice_id)
    if inv is None:  # erased meanwhile
        return True
    lines = (
        await session.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.position)
        )
    ).all()
    page_lines = await session.scalar(
        select(Page.lines)
        .join(Document, (Document.file_id == Page.file_id) & (Document.page_from == Page.page_no))
        .where(Document.id == inv.document_id)
    )
    # pages.lines holds docintel.types.Line dicts in reading order.
    first_page = "\n".join(ln["text"] for ln in page_lines or [])
    search_text = build_search_text(inv, lines, first_page) or None
    if (
        search_text == inv.search_text
        and inv.embedding is not None
        and inv.embedding_model == client.MODEL
    ):
        return True
    inv.search_text = search_text
    inv.embedding = inv.embedding_model = None
    ok = True
    if search_text:
        try:
            [inv.embedding] = await embed([search_text], "doc")
            inv.embedding_model = client.MODEL
        except (TransientError, PermanentError) as e:
            log.warning("embedding failed", extra={"invoice_id": str(invoice_id), "error": e.code})
            ok = False
    await session.flush()
    return ok


async def unindexed() -> list[UUID]:
    """Invoices with no current embedding (an embedding call failed, or the model changed)."""
    async with session_scope() as s:
        rows = await s.scalars(
            select(Invoice.id)
            .where(Invoice.embedding.is_(None) | (Invoice.embedding_model != client.MODEL))
            .order_by(Invoice.id)
        )
        return list(rows)
