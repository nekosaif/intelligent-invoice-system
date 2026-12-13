"""Validation rules (spec §8), duplicate detection and review routing.

`validate` is pure: `today` is injected and every comparison is Decimal. Tolerances are the
spec §8 values (the same constants as pipeline/confidence.py arithmetic_ok, kept in step by hand).
Amounts keep their printed sign; only `negative_amount` looks at it.

`flags` (validate keyword) carries what only the caller knows: any of `uncertain_split`,
`low_quality_scan`, `suspicious_content`. Each becomes a warning issue; other values are ignored.

`meta` is the invoice's field_meta: {field: {"confidence": float, "rejected": {...} | None,
"notes": [str]}}. A field with a rejected entry gives `ungrounded_value`; a note
`ambiguous_date` gives `ambiguous_date`; confidence below `threshold` gives `low_confidence`.

`line_notes` maps a stored line position to that line's meta notes. Any cell grounding refused
(`<cell>:not_visible`, `<cell>:ungrounded:<reason>`) gives ONE `ungrounded_value` warning, field
`line_items`, details {"cells": [{position, column, reason}]} with stored positions (Fable final
review A, I1). It only routes the document to review; no value changes. The caller leaves out
lines a reviewer set.

Issue `details` carry the numbers the UI writes its sentence from (contracts §9): money as
docintel.money.to_wire strings, dates ISO, confidence and threshold as numbers; `message` is a
developer string. A line issue's `field` is `line_items[<n>].amount` with n = list index + 1 and
`details.position` the list index; validation.review.line_position maps both to the stored
position.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from rapidfuzz.distance import Levenshtein
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.money import to_wire
from docintel.pipeline.ground import _ISO4217  # pyright: ignore[reportPrivateUsage]
from docintel.validation.arith import line_failures, sum_verdict, totals_ok

Severity = Literal["error", "warning", "info"]
_REQUIRED = ("invoice_number", "invoice_date", "supplier_name", "total", "currency")
_OPTIONAL = ("customer_name", "subtotal", "tax")
_FLAG_CODES = ("uncertain_split", "low_quality_scan", "suspicious_content")


class Issue(BaseModel):
    code: str
    severity: Severity
    field: str | None = None
    message: str
    details: dict[str, Any] = {}


class InvoiceValues(BaseModel):
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = None


class LineValues(BaseModel):
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


def validate(
    inv: InvoiceValues,
    lines: Sequence[LineValues],
    meta: Mapping[str, Mapping[str, Any]],
    *,
    doc_type: str,
    today: date,
    threshold: float,
    flags: Iterable[str] = (),
    line_notes: Mapping[int, Sequence[str]] = {},
) -> list[Issue]:
    out: list[Issue] = []

    def add(code: str, sev: Severity, field: str | None, msg: str, **details: Any) -> None:
        out.append(Issue(code=code, severity=sev, field=field, message=msg, details=details))

    for names, sev in ((_REQUIRED, "error"), (_OPTIONAL, "warning")):
        for f in names:
            if getattr(inv, f) is None:
                add("missing_field", sev, f, f"{f} is missing")  # type: ignore[arg-type]

    for pos in line_failures([(ln.quantity, ln.unit_price, ln.amount) for ln in lines]):
        q, p, a = lines[pos].quantity, lines[pos].unit_price, lines[pos].amount
        add(
            "line_amount_mismatch",
            "error",
            f"line_items[{pos + 1}].amount",
            f"line {pos + 1}: quantity x unit price differs from amount",
            position=pos,
            quantity=to_wire(q),
            unit_price=to_wire(p),
            expected=to_wire(q * p) if q is not None and p is not None else None,
            actual=to_wire(a),
        )

    amounts = [ln.amount for ln in lines]
    verdict = sum_verdict(amounts, inv.subtotal, inv.total)
    lines_sum = sum((a for a in amounts if a is not None), Decimal(0))  # all set unless skipped
    if inv.subtotal is not None and verdict == "tax_inclusive":
        add(
            "lines_tax_inclusive",
            "info",
            "line_items",
            "line amounts include tax",
            actual=to_wire(lines_sum),
            total=to_wire(inv.total),
        )
    elif verdict == "mismatch":
        add(
            "lines_sum_mismatch",
            "error",
            "line_items",
            f"line amounts do not add up to subtotal {inv.subtotal}",
            expected=to_wire(inv.subtotal),
            actual=to_wire(lines_sum),
        )

    if (
        inv.subtotal is not None
        and inv.tax is not None
        and totals_ok(inv.subtotal, inv.tax, inv.total) is False
    ):
        add(
            "totals_mismatch",
            "warning",
            "total",
            "subtotal + tax differs from total",
            subtotal=to_wire(inv.subtotal),
            tax=to_wire(inv.tax),
            expected=to_wire(inv.subtotal + inv.tax),
            actual=to_wire(inv.total),
        )

    if inv.total is not None and inv.total < 0 and doc_type != "credit_note":
        add(
            "negative_amount",
            "warning",
            "total",
            "negative total on a document that is not a credit note",
            actual=to_wire(inv.total),
        )

    if inv.currency is not None and inv.currency.upper() not in _ISO4217:
        add(
            "invalid_currency",
            "error",
            "currency",
            f"{inv.currency!r} is not an ISO 4217 code",
            actual=inv.currency,
        )

    if inv.invoice_date is not None:
        d = inv.invoice_date
        if d > today + timedelta(days=1):
            add(
                "date_in_future",
                "warning",
                "invoice_date",
                "invoice date is in the future",
                actual=d.isoformat(),
                today=today.isoformat(),
            )
        try:
            cutoff = today.replace(year=today.year - 10)
        except ValueError:  # Feb 29
            cutoff = today.replace(year=today.year - 10, day=28)
        if d < cutoff:
            add(
                "date_too_old",
                "warning",
                "invoice_date",
                "invoice date is older than 10 years",
                actual=d.isoformat(),
                cutoff=cutoff.isoformat(),
            )

    for name, m in meta.items():
        conf = m.get("confidence")
        if (
            conf is not None
            and conf < threshold
            and (name not in InvoiceValues.model_fields or getattr(inv, name) is not None)
        ):
            add(
                "low_confidence",
                "warning",
                name,
                f"{name} confidence {conf:.2f} is below {threshold}",
                confidence=conf,
                threshold=threshold,
            )
        if rejected := m.get("rejected"):
            add(
                "ungrounded_value",
                "warning",
                name,
                f"candidate for {name} was rejected by grounding",
                reason=rejected.get("reason") if isinstance(rejected, dict) else None,
            )
        sig = m.get("signals") or {}
        if "ambiguous_date" in (m.get("notes") or ()) or sig.get("ambiguous") == 1.0:
            add("ambiguous_date", "warning", name, f"{name} could be read day-first or month-first")

    cells = [
        {"position": pos, "column": col, "reason": rest.removeprefix("ungrounded:")}
        for pos, notes in sorted(line_notes.items())
        for col, _, rest in (n.partition(":") for n in notes)
        if rest == "not_visible" or rest.startswith("ungrounded:")
    ]
    if cells:
        add(
            "ungrounded_value",
            "warning",
            "line_items",
            f"{len(cells)} line item cell(s) rejected by grounding",
            cells=cells,
        )

    given = set(flags)
    for code in _FLAG_CODES:
        if code in given:
            add(code, "warning", None, code.replace("_", " "))
    return out


def needs_review(issues: Sequence[Issue]) -> bool:
    return any(i.severity in ("error", "warning") for i in issues)


async def lock_duplicate_key(
    session: AsyncSession, supplier_norm: str | None, number_norm: str | None
) -> None:
    """Take the transaction-scoped advisory lock for (supplier, number); no-op if either is null.

    Task 18's persist must call this BEFORE inserting or updating the invoice, then
    find_duplicates in the same transaction, then commit (contracts §2, R37).
    """
    if supplier_norm and number_norm:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
            {"k": f"{supplier_norm}|{number_norm}"},
        )


# Ruling R57: an invoice's source class is "sheet" (a spreadsheet file's row) or "document"
# (a PDF or image). Duplicates are looked for within one class only: a register that lists the
# invoices also uploaded as PDFs is the cross-verification case (reconciliation), not duplication.
SHEET_KINDS = ("xlsx", "xls", "csv")
_SHEET = (
    "EXISTS (SELECT 1 FROM documents d JOIN files f ON f.id = d.file_id "
    "WHERE d.id = invoices.document_id AND f.kind IN ('xlsx', 'xls', 'csv'))"
)

_ME = (
    "SELECT supplier_norm, number_norm, total, invoice_date, "  # noqa: S608 (constant SQL, no input)
    f"{_SHEET} AS sheet FROM invoices WHERE id = :id"
)
_ORIGINAL = (
    "SELECT id FROM invoices WHERE supplier_norm = :s AND number_norm = :n "  # noqa: S608 (constant SQL, no input)
    f"AND id < :id AND {_SHEET} = :sheet ORDER BY id LIMIT 1"
)
_NEAR = (
    "SELECT id, number_norm FROM invoices WHERE supplier_norm = :s AND total = :t "  # noqa: S608 (constant SQL, no input)
    "AND invoice_date = :d AND number_norm IS NOT NULL AND id <> :id "
    f"AND {_SHEET} = :sheet"
)

_CLASS = f"SELECT {_SHEET} FROM invoices WHERE id = :id"  # noqa: S608 (constant SQL)


async def find_duplicates(session: AsyncSession, invoice_id: UUID) -> list[Issue]:
    """Duplicate issues for one invoice, among invoices of its own source class (R57). The
    caller owns the transaction. The original is the matching invoice with the smallest id
    (uuidv7, assigned at insert after the lock)."""
    me = (
        await session.execute(
            text(_ME),
            {"id": invoice_id},
        )
    ).one()
    if not me.supplier_norm or not me.number_norm:
        return []
    await lock_duplicate_key(session, me.supplier_norm, me.number_norm)
    out: list[Issue] = []
    original = (
        await session.execute(
            text(_ORIGINAL),
            {"s": me.supplier_norm, "n": me.number_norm, "id": invoice_id, "sheet": me.sheet},
        )
    ).first()
    if original:
        out.append(
            Issue(
                code="duplicate_invoice",
                severity="error",
                field="invoice_number",
                message="same supplier and invoice number as an earlier invoice",
                details={"original_invoice_id": str(original.id)},
            )
        )
    if me.total is not None and me.invoice_date is not None:
        rows = await session.execute(
            text(_NEAR),
            {
                "s": me.supplier_norm,
                "t": me.total,
                "d": me.invoice_date,
                "id": invoice_id,
                "sheet": me.sheet,
            },
        )
        for r in rows:
            if Levenshtein.distance(me.number_norm, r.number_norm) == 1:
                out.append(
                    Issue(
                        code="possible_duplicate",
                        severity="warning",
                        field="invoice_number",
                        message="near-identical invoice number, same supplier, total and date",
                        details={"other_invoice_id": str(r.id)},
                    )
                )
    return out


async def is_sheet(session: AsyncSession, invoice_id: UUID) -> bool:
    """The invoice's source class (R57): True for a spreadsheet row."""
    got = await session.scalar(
        text(_CLASS),
        {"id": invoice_id},
    )
    return bool(got)
