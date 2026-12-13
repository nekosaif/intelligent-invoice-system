"""Stages `persist` and `validate` (spec §6, contracts §2): write one document's invoice.

persist_extraction (one transaction, the caller's):
1. read the stored invoice, take the duplicate-key advisory locks of its old key, its new key and
   every invoice those keys could pair with, in sorted order (the same order PATCH uses, so the
   two never deadlock), then lock the invoice row (SELECT ... FOR UPDATE);
2. merge: a field whose field_meta source is "human" keeps its stored value and meta; stored line
   items are kept whole when any line carries a human correction;
3. insert or update the invoice (version + 1 on every update; a value change sends a human
   approve/reject back to needs_review), replace the line items, record the LLM runs;
4. find_duplicates for this invoice and re-check the counterparts under the old and new keys
   (R37, R47), in the same transaction.

revalidate (stage `validate`, its own transaction): the spec §8 rules except duplicates (written
under the lock above and left alone here), then review routing: auto_approved when no error or
warning is open, else needs_review. A human approve/reject is never changed here.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import delete, exists, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.ai.provider import LLMResult
from docintel.db.models import Correction, ExtractionRun, Invoice, LineItem, ValidationIssue
from docintel.money import to_wire
from docintel.pipeline.ground import normalize_number, normalize_supplier
from docintel.validation.review import (
    DUPLICATE_CODES,
    Key,
    counterparts,
    line_position,
    recheck_duplicates,
    related_keys,
    validation_meta,
)
from docintel.validation.rules import (
    InvoiceValues,
    Issue,
    LineValues,
    find_duplicates,
    is_sheet,
    lock_duplicate_key,
    needs_review,
    validate,
)

FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
LINE_COLS = ("description", "quantity", "unit_price", "amount")
SCHEMA_VERSION = 1
_NOBODY = UUID(int=0)  # "no invoice yet" for the counterpart queries


@dataclass
class Extracted:
    """One document's result, ready to store. values: typed (str, date, Decimal or None);
    meta: field_meta per field (contracts §2); lines: {position, description, quantity,
    unit_price, amount, meta}."""

    doc_type: str
    values: dict[str, Any]
    meta: dict[str, dict[str, Any]]
    lines: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Run:
    """One extraction_runs row: every LLM call of one stage (their usage summed)."""

    provider: str
    stage: str  # extract | verify | repair | segment | map | query
    prompt_version: str
    results: Sequence[LLMResult[Any]]
    raw_output: dict[str, Any]
    status: str = "succeeded"  # "failed": the stage ended in an error; the calls still cost


def merge(
    stored: dict[str, Any], stored_meta: dict[str, Any], new: Extracted
) -> tuple[dict[str, Any], dict[str, Any]]:
    values: dict[str, Any] = {}
    # The reviewer's `line_items` marker carries over; other keys (a doc_type_changed note)
    # belong to the run that wrote them.
    meta: dict[str, Any] = {k: v for k, v in stored_meta.items() if k == "line_items"}
    for f in FIELDS:
        if (stored_meta.get(f) or {}).get("source") == "human":
            values[f], meta[f] = stored.get(f), stored_meta[f]
        else:
            values[f] = new.values.get(f)
            meta[f] = new.meta.get(f) or {
                "confidence": 0.0,
                "source": "model",
                "evidence": [],
                "raw_text": None,
                "signals": {},
                "rejected": None,
                "notes": [],
            }
    return values, meta


def keep_lines(stored: Iterable[dict[str, Any]], stored_meta: dict[str, Any]) -> bool:
    """A reviewer edited the line items (changed, added or deleted a line): the stored list
    stands, as one whole-list edit (R47). The marker is field_meta["line_items"]; a line's own
    meta covers rows corrected before the marker existed."""
    if (stored_meta.get("line_items") or {}).get("source") == "human":
        return True
    return any((ln.get("meta") or {}).get("source") == "human" for ln in stored)


def usage(results: Sequence[LLMResult[Any]]) -> dict[str, Any]:
    costs = [r.cost_usd for r in results if r.cost_usd is not None]
    return {
        "input_tokens": sum(r.input_tokens for r in results),
        "output_tokens": sum(r.output_tokens for r in results),
        "cost_usd": to_wire(sum(costs, Decimal(0))) if costs else None,
        "latency_ms": sum(r.latency_ms for r in results),
    }


async def record_run(s: AsyncSession, document_id: UUID | None, run: Run) -> UUID:
    """One extraction_runs row; document_id None for a call of no document (a search parse)."""
    row = ExtractionRun(
        document_id=document_id,
        provider=run.provider,
        model=run.results[0].model if run.results else "",
        prompt_version=run.prompt_version,
        schema_version=SCHEMA_VERSION,
        raw_output=run.raw_output,
        usage=usage(run.results),
        status=run.status,
    )
    s.add(row)
    await s.flush()
    return row.id


async def record_failed_run(s: AsyncSession, document_id: UUID, run_no: int, run: Run) -> None:
    """At most ONE failed row per document, stage and run (fix round 2): a retried attempt
    adds its calls' usage to the row the first failed attempt wrote and keeps the last error."""
    row = await s.scalar(
        select(ExtractionRun)
        .where(
            ExtractionRun.document_id == document_id,
            ExtractionRun.status == "failed",
            ExtractionRun.raw_output["stage"].astext == run.stage,
            ExtractionRun.raw_output["run_no"].astext == str(run_no),
        )
        .with_for_update()
    )
    if row is None:
        await record_run(s, document_id, run)
        return
    before = row.usage or {}
    now = usage(run.results)
    costs = [c for c in (before.get("cost_usd"), now["cost_usd"]) if c is not None]
    row.usage = {
        "input_tokens": int(before.get("input_tokens") or 0) + now["input_tokens"],
        "output_tokens": int(before.get("output_tokens") or 0) + now["output_tokens"],
        "cost_usd": to_wire(sum((Decimal(c) for c in costs), Decimal(0))) if costs else None,
        "latency_ms": int(before.get("latency_ms") or 0) + now["latency_ms"],
    }
    row.raw_output = {**(row.raw_output or {}), **run.raw_output}
    if run.results and not row.model:
        row.model = run.results[0].model
    await s.flush()


def _line_values(ln: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(ln.get(c) for c in LINE_COLS)


async def persist_extraction(
    s: AsyncSession, document_id: UUID, ex: Extracted, runs: Sequence[Run] = ()
) -> UUID:
    """Upsert the document's invoice (module docstring); returns its id."""
    q = select(Invoice).where(Invoice.document_id == document_id)
    inv = await s.scalar(q)
    before = Key(inv.supplier_norm, inv.number_norm, inv.total, inv.invoice_date) if inv else None
    me = inv.id if inv else _NOBODY
    # The keys use the merged values (a human-kept supplier name wins); merging needs the row,
    # which is re-read under its lock below. A PATCH moving the key in between only adds a key.
    stored_meta = (inv.field_meta or {}) if inv else {}
    values, _ = merge({f: getattr(inv, f) for f in FIELDS} if inv else {}, stored_meta, ex)
    sn = normalize_supplier(values["supplier_name"] or "") or None
    nn = normalize_number(values["invoice_number"] or "") or None
    after = Key(sn, nn, values["total"], values["invoice_date"])
    keys = [k for k in (before, after) if k is not None]
    for key in sorted(await related_keys(s, me, *keys)):
        await lock_duplicate_key(s, *key)

    inv = await s.scalar(q.with_for_update().execution_options(populate_existing=True))
    stored = {f: getattr(inv, f) for f in FIELDS} if inv else {}
    values, meta = merge(stored, (inv.field_meta or {}) if inv else {}, ex)
    sn = normalize_supplier(values["supplier_name"] or "") or None
    nn = normalize_number(values["invoice_number"] or "") or None
    if inv is not None and (inv.supplier_norm, inv.number_norm) != (
        before.supplier_norm if before else None,
        before.number_norm if before else None,
    ):  # moved since the first read: lock that key too (out of order; a deadlock retries)
        await lock_duplicate_key(s, inv.supplier_norm, inv.number_norm)
    if (sn, nn) != (after.supplier_norm, after.number_norm):
        await lock_duplicate_key(s, sn, nn)
    row = {
        **values,
        "supplier_norm": sn,
        "number_norm": nn,
        "field_meta": meta,
        "document_type": ex.doc_type,
    }

    old_lines: list[dict[str, Any]] = []
    if inv is None:
        invoice_id: UUID = (
            await s.execute(
                insert(Invoice).values(document_id=document_id, **row).returning(Invoice.id)
            )
        ).scalar_one()
    else:
        invoice_id = inv.id
        old_lines = [
            {"position": ln.position, **{c: getattr(ln, c) for c in LINE_COLS}, "meta": ln.meta}
            for ln in await s.scalars(
                select(LineItem)
                .where(LineItem.invoice_id == invoice_id)
                .order_by(LineItem.position)
            )
        ]
    replace = inv is None or not (
        keep_lines(old_lines, inv.field_meta or {})
        or await s.scalar(  # a line correction recorded without the marker (older rows)
            select(
                exists().where(
                    Correction.invoice_id == invoice_id, Correction.field_path.like("line_items[%")
                )
            )
        )
    )
    if inv is not None:
        changed = any(values[f] != stored[f] for f in FIELDS) or (
            replace and list(map(_line_values, old_lines)) != list(map(_line_values, ex.lines))
        )
        status = inv.review_status
        if changed and status in ("approved", "rejected", "auto_approved"):
            status = "needs_review"  # the decision was about other values; validate re-routes
        await s.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id)
            .values(**row, review_status=status, version=Invoice.version + 1)
            .execution_options(synchronize_session=False)
        )
    if replace:
        await s.execute(delete(LineItem).where(LineItem.invoice_id == invoice_id))
        if ex.lines:
            await s.execute(insert(LineItem), [{"invoice_id": invoice_id, **ln} for ln in ex.lines])
    for run in runs:
        await record_run(s, document_id, run)
    await s.flush()

    found = await find_duplicates(s, invoice_id)
    await s.execute(
        delete(ValidationIssue).where(
            ValidationIssue.invoice_id == invoice_id,
            ValidationIssue.resolved_at.is_(None),
            ValidationIssue.code.in_(DUPLICATE_CODES),
        )
    )
    s.add_all(ValidationIssue(invoice_id=invoice_id, **i.model_dump()) for i in found)
    await s.flush()
    sheet = await is_sheet(s, invoice_id)  # R57: re-check this invoice's source class only
    for other in await counterparts(
        s, invoice_id, *keys, Key(sn, nn, after.total, after.invoice_date), sheet=sheet
    ):
        await recheck_duplicates(s, other)
    return invoice_id


async def revalidate(
    s: AsyncSession,
    invoice_id: UUID,
    *,
    flags: Iterable[str],
    threshold: float,
    today: date,
    extra: Sequence[Issue] = (),
) -> None:
    """Stage `validate` for one invoice (module docstring)."""
    inv = await s.get(Invoice, invoice_id, with_for_update=True, populate_existing=True)
    if inv is None:
        return
    rows = list(
        await s.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.position)
        )
    )
    lines = [{"position": ln.position, **{c: getattr(ln, c) for c in LINE_COLS}} for ln in rows]
    # I1: refused line cells route to review; lines a reviewer set (or a reviewer's whole list)
    # are settled, like validation_meta does for header fields.
    human_list = ((inv.field_meta or {}).get("line_items") or {}).get("source") == "human"
    line_notes = {
        ln.position: list((ln.meta or {}).get("notes") or [])
        for ln in rows
        if not human_list and (ln.meta or {}).get("source") != "human"
    }
    issues = validate(
        InvoiceValues(**{f: getattr(inv, f) for f in FIELDS}),
        [LineValues(**{c: ln[c] for c in ("quantity", "unit_price", "amount")}) for ln in lines],
        validation_meta(inv.field_meta or {}),
        doc_type=inv.document_type or "invoice",
        today=today,
        threshold=threshold,
        flags=flags,
        line_notes=line_notes,
    )
    issues = [*(line_position(i, lines) for i in issues), *extra]
    await s.execute(
        delete(ValidationIssue).where(
            ValidationIssue.invoice_id == invoice_id,
            ValidationIssue.resolved_at.is_(None),
            ValidationIssue.code.not_in(DUPLICATE_CODES),
        )
    )
    s.add_all(ValidationIssue(invoice_id=invoice_id, **i.model_dump()) for i in issues)
    await s.flush()
    open_dup = await s.scalar(
        select(
            exists().where(
                ValidationIssue.invoice_id == invoice_id,
                ValidationIssue.resolved_at.is_(None),
                ValidationIssue.code.in_(DUPLICATE_CODES),
                ValidationIssue.severity.in_(("error", "warning")),
            )
        )
    )
    review = needs_review(issues) or bool(open_dup)
    status = inv.review_status
    if status in ("auto_approved", "needs_review"):
        # A reviewer touched it: only a person approves it (a re-extraction never does).
        human = await s.scalar(select(exists().where(Correction.invoice_id == invoice_id)))
        status = "needs_review" if review or human else "auto_approved"
    await s.execute(
        update(Invoice)
        .where(Invoice.id == invoice_id)
        .values(needs_review=review, review_status=status, version=Invoice.version + 1)
        .execution_options(synchronize_session=False)
    )
