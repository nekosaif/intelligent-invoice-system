"""The three arithmetic checks of spec §8, shared by validate() and confidence.arithmetic_ok.

Semantics match pipeline/confidence.arithmetic_ok: the lines-vs-subtotal check runs only when
every line has an amount.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

LINE_TOL = Decimal("0.02")
TOTALS_TOL = Decimal("0.02")
SUM_TOL_CAP = Decimal("0.10")
SumVerdict = Literal["ok", "tax_inclusive", "mismatch", "skipped"]


def line_failures(
    rows: Sequence[tuple[Decimal | None, Decimal | None, Decimal | None]],
) -> list[int]:
    """Positions of (quantity, unit_price, amount) rows with |q * p - amount| > 0.02."""
    return [
        i
        for i, (q, p, a) in enumerate(rows)
        if q is not None and p is not None and a is not None and abs(q * p - a) > LINE_TOL
    ]


def sum_tol(n: int) -> Decimal:
    return min(SUM_TOL_CAP, Decimal("0.01") * max(1, n))


def _sum(amounts: Sequence[Decimal | None]) -> Decimal | None:
    """Σ amounts; None when there are no lines or any amount is missing."""
    if not amounts or any(a is None for a in amounts):
        return None
    return sum((a for a in amounts if a is not None), Decimal(0))


def sum_matches_total(amounts: Sequence[Decimal | None], total: Decimal | None) -> bool:
    """Σ amounts within tolerance of total, whatever subtotal is (subtotal == total == Σ passes)."""
    s = _sum(amounts)
    return s is not None and total is not None and abs(s - total) <= sum_tol(len(amounts))


def sum_verdict(
    amounts: Sequence[Decimal | None], subtotal: Decimal | None, total: Decimal | None
) -> SumVerdict:
    s = _sum(amounts)
    if s is None:
        return "skipped"
    tol = sum_tol(len(amounts))
    if subtotal is not None and abs(s - subtotal) <= tol:
        return "ok"
    if sum_matches_total(amounts, total):
        return "tax_inclusive"
    return "skipped" if subtotal is None else "mismatch"


def totals_ok(subtotal: Decimal | None, tax: Decimal | None, total: Decimal | None) -> bool | None:
    """None when a part is missing."""
    if subtotal is None or tax is None or total is None:
        return None
    return abs(subtotal + tax - total) <= TOTALS_TOL
