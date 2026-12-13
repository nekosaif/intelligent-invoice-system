"""Spreadsheet extraction (spec §6): one LLM call per sheet maps columns, code reads every row.

No LLM sees a row value past the 20-row preview. Row cells arrive as the parser gives them
(contract §3): strings or None for CSV; str / int / float / None for workbooks (dates already ISO
strings). Evidence is a spreadsheet cell reference such as `Invoices!C7`.

Row positions: `rows_to_invoices` takes the rows AFTER the header row, in sheet order, so its
first row sits at 1-based sheet row `header_row + 2` (row 1 when header_row is None).
"""

import logging
import re
from collections.abc import Collection, Iterable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMProvider, LLMRefused
from docintel.ai.schema import SheetColumns, SheetMapping
from docintel.pipeline.ground import (
    normalize_currency,
    normalize_number,
    parse_amounts,
    parse_dates,
)
from docintel.pipeline.layout import wrap_document
from docintel.types import Line, PageText, Span

log = logging.getLogger(__name__)

PREVIEW_ROWS = 20
_CELL_CHARS = 60
_TOTAL_WORDS = frozenset({"total", "totals", "grand total", "sum", "subtotal"})
_MONEY = ("subtotal", "tax", "total")
_LINE_MONEY = ("quantity", "unit_price", "amount")
_TEXT = ("invoice_number", "supplier_name", "customer_name")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ].*)?$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")

# Fields that share a "kind" cannot share a column (see validate_mapping).
_KIND = {
    "invoice_number": "id", "description": "id",
    "supplier_name": "party", "customer_name": "party",
    "invoice_date": "date", "currency": "currency",
    "subtotal": "money", "tax": "money", "total": "money", "unit_price": "money",
    "amount": "money", "quantity": "quantity",
}  # fmt: skip

Cell = Any  # str | int | float | None


class SheetLine(BaseModel):
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    amount: Decimal | None
    evidence: dict[str, str]
    notes: list[str] = []  # e.g. inherited_invoice_number


class SheetInvoice(BaseModel):
    invoice_number: str | None
    number_norm: str | None
    invoice_date: str | None  # ISO
    supplier_name: str | None
    customer_name: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    currency: str | None
    line_items: list[SheetLine]
    evidence: dict[str, str]  # field -> "Sheet!C7"
    notes: list[str]  # e.g. ambiguous_date, unparseable_total


# ---------------------------------------------------------------- helpers


def col_letter(i: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _ref(sheet: str, row: int, col: int) -> str:
    name = sheet if re.fullmatch(r"\w+", sheet) else "'" + sheet.replace("'", "''") + "'"
    return f"{name}!{col_letter(col)}{row}"


def _empty(c: Cell) -> bool:
    return c is None or (isinstance(c, str) and not c.strip())


def _cell(row: Sequence[Cell], i: int | None) -> Cell:
    return row[i] if i is not None and 0 <= i < len(row) else None


def _text(c: Cell) -> str | None:
    if _empty(c):
        return None
    if isinstance(c, float) and c.is_integer():
        return str(int(c))
    return str(c).strip()


# I7: a "." proven to group thousands somewhere in a column: "1.234,56" or "1.234.567".
_DOT_GROUPS = re.compile(r"\d\.\d{3}(?:\.\d{3})*,\d|\d\.\d{3}\.\d{3}")


def dot_grouped_columns(rows: Iterable[Sequence[Cell]]) -> set[int]:
    """Columns whose string cells prove "." a thousands mark (_DOT_GROUPS). In the others a
    lone "." is the decimal point, as a sheet writes numbers: "12.500" is 12.5, never 12500."""
    return {
        j for row in rows for j, c in enumerate(row) if isinstance(c, str) and _DOT_GROUPS.search(c)
    }


def _amount(c: Cell, field: str, notes: list[str], dot_groups: bool = False) -> Decimal | None:
    if _empty(c):
        return None
    if isinstance(c, bool):
        notes.append(f"unparseable_{field}")
        return None
    if isinstance(c, int | float):
        try:
            d = Decimal(str(c))  # str of the JSON value, never Decimal(float)
        except InvalidOperation:
            d = Decimal("NaN")
        if d.is_finite():
            return d
        notes.append(f"unparseable_{field}")
        return None
    found = parse_amounts(str(c), dot_decimal=not dot_groups)
    if len(found) == 1:
        return found[0]
    notes.append(f"unparseable_{field}")
    return None


def _date(c: Cell, notes: list[str]) -> str | None:
    if _empty(c):
        return None
    s = str(c).strip()
    if _ISO.match(s):
        try:
            return date.fromisoformat(s[:10]).isoformat()
        except ValueError:
            pass
    hits = parse_dates(s)
    if not hits:
        notes.append("unparseable_invoice_date")
        return None
    if hits[0][1]:  # ambiguous: parse_dates lists the day-first reading first
        notes.append("ambiguous_date")
    return hits[0][0].isoformat()


# ---------------------------------------------------------------- map_sheet


def _preview_text(preview: Sequence[Sequence[Cell]]) -> str:
    """`[rN] c0: a | c1: b` for the first 20 non-empty rows; N is the row's index in `preview`."""
    out: list[str] = []
    for n, row in enumerate(preview):
        if all(_empty(c) for c in row):
            continue
        if len(out) == PREVIEW_ROWS:
            break
        cells = []
        for j, c in enumerate(row):
            t = "" if c is None else _CONTROL.sub(" ", str(c)).strip()
            cells.append(f"c{j}: {t[:_CELL_CHARS]}".rstrip())
        out.append(f"[r{n}] " + " | ".join(cells))
    return "\n".join(out)


def _other() -> SheetMapping:
    return SheetMapping(
        kind="other",
        header_row=None,
        columns=SheetColumns(**dict.fromkeys(SheetColumns.model_fields)),
    )


async def map_sheet(preview: list[list[Cell]], llm: LLMProvider) -> SheetMapping:
    """One call per sheet. Callers pass the UNFILTERED leading rows of the sheet; header_row is
    then an absolute 0-based sheet row index (header_row and `[rN]` index into `preview`).
    A refusal, invalid output or overflow
    returns kind "other" (the sheet is skipped); it never fails the file.
    """
    try:
        res = await llm.complete(
            stage="map",
            system=load_prompt("map_columns")[0],
            text=wrap_document(_preview_text(preview)),
            schema=SheetMapping,
        )
    except (LLMRefused, LLMInvalidOutput, LLMContextOverflow) as e:
        log.warning("map_sheet failed (%s); sheet treated as other", e)
        return _other()
    return res.parsed


def validate_mapping(m: SheetMapping, preview: list[list[Cell]]) -> SheetMapping:
    """Drop mappings code cannot back up.

    1. A column survives only if its index is in range and the header row's cell there is
       non-empty. No usable header row (None, or outside the preview) drops every column.
    2. Two fields on one column: if their kinds differ (a "€ 100" column feeding currency and
       total) both stay; if they share a kind (total + amount, supplier + customer) the column is
       ambiguous and both are dropped. Kinds: id, party, date, currency, money, quantity.
    """
    cols = m.columns.model_dump()
    hr = m.header_row
    header = preview[hr] if hr is not None and 0 <= hr < len(preview) else None
    for k, v in cols.items():
        if v is None:
            continue
        if header is None or not 0 <= v < len(header) or _empty(header[v]):
            cols[k] = None
    for col in {v for v in cols.values() if v is not None}:
        fields = [k for k, v in cols.items() if v == col]
        for k in fields:
            if sum(_KIND[o] == _KIND[k] for o in fields) > 1:
                cols[k] = None
    return SheetMapping(kind=m.kind, header_row=hr, columns=SheetColumns(**cols))


# ---------------------------------------------------------------- rows_to_invoices


def _is_total_row(row: Sequence[Cell], num_col: int | None) -> bool:
    """First text cell is a totals word and the row has no real invoice number: the number cell
    is empty, or is that very label ("Total" sitting in the invoice-number column)."""
    first = next(((j, c) for j, c in enumerate(row) if isinstance(c, str) and c.strip()), None)
    if first is None or first[1].strip().casefold().rstrip(":") not in _TOTAL_WORDS:
        return False
    return _empty(_cell(row, num_col)) or num_col == first[0]


def _read_header(
    row: Sequence[Cell],
    cols: dict[str, int | None],
    sheet: str,
    r: int,
    inv: SheetInvoice,
    dots: Collection[int] = (),
) -> None:
    """Fill the header fields of `inv` that are still empty from this row."""
    for f in (*_TEXT, "invoice_date", "currency", *_MONEY):
        c = cols[f]
        cell = _cell(row, c)
        if c is None or _empty(cell) or getattr(inv, f) is not None:
            continue
        notes: list[str] = []
        if f in _MONEY:
            v: Any = _amount(cell, f, notes, c in dots)
        elif f == "invoice_date":
            v = _date(cell, notes)
        elif f == "currency":
            v = normalize_currency(str(cell))[0]
            if v is None:
                notes.append("unparseable_currency")
        else:
            v = _text(cell)
        inv.notes += notes
        if v is None:
            continue
        setattr(inv, f, v)
        inv.evidence[f] = _ref(sheet, r, c)
        if f == "invoice_number":
            inv.number_norm = normalize_number(v) or None


def _new() -> SheetInvoice:
    return SheetInvoice(
        invoice_number=None, number_norm=None, invoice_date=None, supplier_name=None,
        customer_name=None, subtotal=None, tax=None, total=None, currency=None,
        line_items=[], evidence={}, notes=[],
    )  # fmt: skip


def _line(
    row: Sequence[Cell],
    cols: dict[str, int | None],
    sheet: str,
    r: int,
    inv: Any,
    inherited: bool = False,
    dots: Collection[int] = (),
) -> None:
    notes: list[str] = []
    vals: dict[str, Any] = {"description": _text(_cell(row, cols["description"]))}
    ev: dict[str, str] = {}
    for f in _LINE_MONEY:
        vals[f] = _amount(_cell(row, cols[f]), f, notes, cols[f] in dots)
    for f, v in vals.items():
        c = cols[f]
        if v is not None and c is not None:
            ev[f] = _ref(sheet, r, c)
    inv.notes += notes
    if any(v is not None for v in vals.values()):
        inv.line_items.append(
            SheetLine(
                **vals,
                evidence=ev,
                notes=["inherited_invoice_number"] if inherited else [],
            )
        )


def rows_to_invoices(
    rows: Iterable[Sequence[Cell]],
    m: SheetMapping,
    sheet: str,
    dot_groups: Collection[int] = (),
) -> list[SheetInvoice]:
    """Rows after the header row -> invoices. Streams `rows`; only the invoices are kept.

    register: one invoice per row. line_items: rows grouped by normalised invoice number,
    consecutive or not, in first-seen order. A blank number cell continues the previous numbered
    row's invoice (line note `inherited_invoice_number`); blanks before the first number, or on a
    sheet with no number column, share one number-less invoice flagged `no_invoice_number`.
    header_row contract: callers pass rows[header_row + 1:] here (map_sheet got the UNFILTERED
    leading rows, so header_row is an absolute 0-based sheet index).
    single_invoice / other: nothing (single_invoice goes through the extractor via sheet_as_pages).
    dot_groups: the columns dot_grouped_columns found (string cells there read "." as a
    thousands mark); in every other column a lone "." is the decimal point (I7).
    Skipped: rows where every mapped cell is empty, and rows with no invoice number whose first
    text cell is total / totals / grand total / sum / subtotal.
    """
    if m.kind not in ("register", "line_items"):
        return []
    cols = m.columns.model_dump()
    mapped = [c for c in cols.values() if c is not None]
    first = 1 if m.header_row is None else m.header_row + 2
    out: list[SheetInvoice] = []
    groups: dict[str | None, SheetInvoice] = {}
    last: str | None = None  # key of the most recent numbered row (line_items only)
    for i, row in enumerate(rows):
        r = first + i
        if all(_empty(_cell(row, c)) for c in mapped):
            continue
        if _is_total_row(row, cols["invoice_number"]):
            continue
        key = None
        inherited = False
        if m.kind == "line_items":
            num = _text(_cell(row, cols["invoice_number"]))
            key = (normalize_number(num) if num else "") or None
            inherited = key is None and last is not None
            if inherited:
                key = last
            elif key is not None:
                last = key
            inv = groups.get(key)
            if inv is None:
                inv = groups[key] = _new()
                out.append(inv)
                if key is None:
                    inv.notes.append("no_invoice_number")
        else:
            inv = _new()
            out.append(inv)
        _read_header(row, cols, sheet, r, inv, dot_groups)
        if m.kind == "line_items":
            _line(row, cols, sheet, r, inv, inherited, dot_groups)
    return out


# ---------------------------------------------------------------- single_invoice


def sheet_as_pages(rows: list[list[Cell]], sheet_index: int) -> list[PageText]:
    """A single_invoice sheet as one page for the normal extractor: one Line per non-empty row,
    id `p{sheet_index}l{row}` with the 1-based sheet row, cells joined by a 3-space gap (so the
    columns survive), one Span per cell. Boxes are grid units: x = column, y = row.
    """
    lines: list[Line] = []
    for r, row in enumerate(rows, 1):
        spans = [
            Span(
                text=str(c).strip(), bbox=(float(j), float(r - 1), float(j + 1), float(r)), conf=1.0
            )
            for j, c in enumerate(row)
            if not _empty(c)
        ]
        if not spans:
            continue
        text = "   ".join(s.text for s in spans)
        x1 = spans[-1].bbox[2]
        lines.append(
            Line(
                id=f"p{sheet_index}l{r}", text=text, bbox=(0.0, r - 1.0, x1, float(r)), spans=spans
            )
        )
    width = max((len(r) for r in rows), default=0)
    return [
        PageText(page_no=sheet_index, width=width, height=len(rows), source="sheet", lines=lines)
    ]
