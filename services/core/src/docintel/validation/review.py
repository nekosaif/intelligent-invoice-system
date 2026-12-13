"""Review helpers shared by the invoices API (corrections) and the pipeline's persist and validate
stages: duplicate re-checks on counterpart invoices (contracts §2, rulings R37/R47), the
validation view of field_meta, and line positions in issues. Moved here from api/invoices.py
unchanged so both sides behave the same."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    ColumnElement,
    and_,
    case,
    delete,
    exists,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.db.models import Invoice, ValidationIssue
from docintel.validation.rules import _SHEET as SHEET_SQL  # pyright: ignore[reportPrivateUsage]
from docintel.validation.rules import Issue, find_duplicates

DUPLICATE_CODES = ("duplicate_invoice", "possible_duplicate")


@dataclass(frozen=True)
class Key:
    supplier_norm: str | None
    number_norm: str | None
    total: Decimal | None
    invoice_date: date | None


def match(k: Key) -> list[ColumnElement[bool]]:
    """Invoices that find_duplicates could pair with an invoice holding `k`: the same
    (supplier, number), or the same supplier, total and date (possible_duplicate)."""
    out: list[ColumnElement[bool]] = []
    if k.supplier_norm and k.number_norm:
        out.append(
            tuple_(Invoice.supplier_norm, Invoice.number_norm)
            == tuple_(k.supplier_norm, k.number_norm)
        )
    if k.supplier_norm and k.total is not None and k.invoice_date is not None:
        out.append(
            and_(
                Invoice.supplier_norm == k.supplier_norm,
                Invoice.total == k.total,
                Invoice.invoice_date == k.invoice_date,
                Invoice.number_norm.is_not(None),
            )
        )
    return out


async def counterparts(
    s: AsyncSession, me: UUID, *keys: Key, sheet: bool | None = None
) -> list[UUID]:
    """Invoices that could pair with these keys; `sheet` keeps one source class only (R57: a
    re-check of the other class could never change its duplicates). None: both classes."""
    cond = [c for k in keys for c in match(k)]
    if not cond:
        return []
    q = select(Invoice.id).where(Invoice.id != me, or_(*cond))
    if sheet is not None:
        q = q.where(literal_column(SHEET_SQL, Boolean) == sheet)
    rows = await s.scalars(q.order_by(Invoice.id))
    return list(rows)


async def related_keys(s: AsyncSession, me: UUID, *keys: Key) -> set[tuple[str, str]]:
    """The (supplier, number) lock keys of `keys` and of every invoice they could pair with."""
    out = {(k.supplier_norm, k.number_norm) for k in keys}
    cond = [c for k in keys for c in match(k)]
    if cond:
        rows = await s.execute(
            select(Invoice.supplier_norm, Invoice.number_norm).where(Invoice.id != me, or_(*cond))
        )
        out |= {(r[0], r[1]) for r in rows}
    return {(a, b) for a, b in out if a and b}


async def recheck_duplicates(s: AsyncSession, invoice_id: UUID) -> None:
    """Replace another invoice's open duplicate issues after this change moved a key, and
    bump its version so an approve loaded before this change 409s (R45, R47)."""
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
    still_open = await s.scalar(
        select(
            exists().where(
                ValidationIssue.invoice_id == invoice_id,
                ValidationIssue.resolved_at.is_(None),
                ValidationIssue.severity.in_(("error", "warning")),
            )
        )
    )
    await s.execute(
        update(Invoice)
        .where(Invoice.id == invoice_id)
        .values(
            needs_review=bool(still_open),
            version=Invoice.version + 1,
            # R47 addendum: a counterpart that is now a duplicate leaves auto_approved; a human
            # approval or rejection is never reversed silently (the open issue stays visible).
            review_status=case(
                (
                    and_(Invoice.review_status == "auto_approved", literal(bool(found))),
                    "needs_review",
                ),
                else_=Invoice.review_status,
            ),
        )
        .execution_options(synchronize_session=False)
    )


def validation_meta(field_meta: dict[str, Any]) -> dict[str, Any]:
    """A human-set field is settled: its old grounding rejections, ambiguity notes and model
    confidence no longer raise issues (the stored meta keeps them for the record)."""
    return {
        k: {"confidence": 1.0} if (m or {}).get("source") == "human" else m
        for k, m in field_meta.items()
    }


def line_position(issue: Issue, lines: list[dict[str, Any]]) -> Issue:
    """validate() reports a line by list index; the API speaks the stored 1-based position."""
    idx = issue.details.get("position")
    if issue.code != "line_amount_mismatch" or not isinstance(idx, int) or idx >= len(lines):
        return issue
    pos = lines[idx]["position"]
    return issue.model_copy(
        update={
            "field": f"line_items[{pos}].amount",  # contracts §9 (R53)
            "details": issue.details | {"position": pos},
            "message": f"line {pos}: quantity x unit price differs from amount",
        }
    )
