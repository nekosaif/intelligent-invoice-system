"""Reconcile two invoice sets (spec §9): pair, then diff. Pure code, deterministic.

Pairing
1. Equal `normalize_number` pairs first. If a number occurs several times on one side, the first
   (input order) pairs with the first on the other side; the extras are reported as
   missing_* with note `duplicate_on_side`, never dropped.
2. Leftovers: greedy by sim = 0.5*supplier_ratio + 0.3*(total equal) + 0.2*(date equal), highest
   first, while sim >= 0.8. Ties break by (left input index, right input index).

Blocking (why 10k x 10k is fast): sim >= 0.8 is only reachable with equal totals, and then
either equal dates (supplier_ratio >= 0.6) or identical normalized suppliers (ratio 1.0). So
candidates are generated per total, and within a total only from same-date or same-supplier
partners; only those pairs are fuzzy-scored. Worst case (thousands of invoices sharing one total
AND one date) degrades towards quadratic within that block.

Totals are "equal" when exactly equal as Decimals (the 0.01 tolerance only applies to diffs).
A null total never equals anything, so number-less invoices without a total stay unpaired.
Money in diffs is docintel.money.to_wire (R46).
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from docintel.money import to_wire
from docintel.pipeline.ground import normalize_number, normalize_supplier

TOLERANCE = Decimal("0.01")
THRESHOLD = 0.8


class Inv(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    number: str | None = None
    supplier: str | None = None
    total: Decimal | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    invoice_date: date | None = None
    currency: str | None = None
    line_amounts: list[Decimal] = []  # amount per line item; empty = no line items


class Item(BaseModel):
    left_id: UUID | None
    right_id: UUID | None
    outcome: Literal["match", "mismatch", "missing_left", "missing_right"]
    diffs: dict[str, tuple[str | None, str | None]] = {}  # field -> (left, right)
    notes: list[str] = []


def _sup(inv: Inv) -> str:
    return normalize_supplier(inv.supplier) if inv.supplier else ""


def _diffs(a: Inv, b: Inv) -> dict[str, tuple[str | None, str | None]]:
    out: dict[str, tuple[str | None, str | None]] = {}
    for f in ("total", "subtotal", "tax"):
        x, y = getattr(a, f), getattr(b, f)
        if x is not None and y is not None and abs(x - y) > TOLERANCE:
            out[f] = (to_wire(x), to_wire(y))
    if a.invoice_date and b.invoice_date and a.invoice_date != b.invoice_date:
        out["invoice_date"] = (a.invoice_date.isoformat(), b.invoice_date.isoformat())
    if a.currency and b.currency and a.currency.strip().upper() != b.currency.strip().upper():
        out["currency"] = (a.currency, b.currency)
    if a.line_amounts and b.line_amounts:
        if len(a.line_amounts) != len(b.line_amounts):
            out["line_count"] = (str(len(a.line_amounts)), str(len(b.line_amounts)))
        sa, sb = sum(a.line_amounts, Decimal(0)), sum(b.line_amounts, Decimal(0))
        if abs(sa - sb) > TOLERANCE:
            out["line_sum"] = (to_wire(sa), to_wire(sb))
    return out


def reconcile(left: Sequence[Inv], right: Sequence[Inv]) -> list[Item]:
    pair: dict[int, int] = {}  # left idx -> right idx
    dup_l: set[int] = set()
    dup_r: set[int] = set()

    # 1. equal number
    by_num_l: dict[str, list[int]] = defaultdict(list)
    by_num_r: dict[str, list[int]] = defaultdict(list)
    for i, inv in enumerate(left):
        if inv.number and (n := normalize_number(inv.number)):
            by_num_l[n].append(i)
    for j, inv in enumerate(right):
        if inv.number and (n := normalize_number(inv.number)):
            by_num_r[n].append(j)
    for n, ls in by_num_l.items():
        if rs := by_num_r.get(n):
            pair[ls[0]] = rs[0]
            dup_l.update(ls[1:])
            dup_r.update(rs[1:])

    # 2. leftovers, blocked by total
    paired_r = set(pair.values())
    lo_l = [i for i in range(len(left)) if i not in pair and i not in dup_l]
    lo_r = [j for j in range(len(right)) if j not in paired_r and j not in dup_r]
    sup_r = [_sup(right[j]) for j in range(len(right))]
    blk: dict[Decimal, list[int]] = defaultdict(list)
    for j in lo_r:
        if (t := right[j].total) is not None:
            blk[t].append(j)
    by_date: dict[Decimal, dict[date, list[int]]] = defaultdict(lambda: defaultdict(list))
    by_sup: dict[Decimal, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for t, js in blk.items():
        for j in js:
            if (d := right[j].invoice_date) is not None:
                by_date[t][d].append(j)
            if sup_r[j]:
                by_sup[t][sup_r[j]].append(j)

    cands: list[tuple[float, int, int]] = []
    for i in lo_l:
        t = left[i].total
        if t is None or t not in blk:
            continue
        s = _sup(left[i])
        if not s:
            continue
        d = left[i].invoice_date
        cj = set(by_sup[t].get(s, ()))
        if d is not None:
            cj.update(by_date[t].get(d, ()))
        for j in cj:
            r = fuzz.ratio(s, sup_r[j]) / 100
            eq_d = d is not None and d == right[j].invoice_date
            sim = 0.5 * r + 0.3 + (0.2 if eq_d else 0.0)
            if round(sim, 9) >= THRESHOLD:
                cands.append((sim, i, j))
    cands.sort(key=lambda c: (-c[0], c[1], c[2]))
    used_l: set[int] = set()
    used_r: set[int] = set()
    for _, i, j in cands:
        if i not in used_l and j not in used_r:
            pair[i] = j
            used_l.add(i)
            used_r.add(j)

    # build output: left order, then unpaired right
    items: list[Item] = []
    for i, a in enumerate(left):
        pj = pair.get(i)
        if pj is None:
            items.append(
                Item(
                    left_id=a.id,
                    right_id=None,
                    outcome="missing_right",
                    notes=["duplicate_on_side"] if i in dup_l else [],
                )
            )
        else:
            df = _diffs(a, right[pj])
            items.append(
                Item(
                    left_id=a.id,
                    right_id=right[pj].id,
                    outcome="mismatch" if df else "match",
                    diffs=df,
                )
            )
    matched_r = set(pair.values())
    for j, b in enumerate(right):
        if j not in matched_r:
            items.append(
                Item(
                    left_id=None,
                    right_id=b.id,
                    outcome="missing_left",
                    notes=["duplicate_on_side"] if j in dup_r else [],
                )
            )
    return items
