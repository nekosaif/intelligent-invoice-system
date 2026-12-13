import time
from decimal import Decimal
from typing import Any

from docintel.reconcile.match import Inv, reconcile


def iv(
    number: str | None,
    supplier: str,
    total: str,
    d: str | None = None,
    tax: str | None = None,
    **kw: Any,
) -> Inv:
    return Inv(number=number, supplier=supplier, total=total, invoice_date=d, tax=tax, **kw)


def test_pdf_set_against_register() -> None:
    left = [
        iv("INV-1", "Acme", "100.00"),
        iv("INV-2", "Bolt", "100.00"),
        iv("INV-3", "Cog", "70.00"),
    ]
    right = [
        iv("inv 1", "ACME", "100.00"),
        iv("INV-2", "Bolt", "110.00"),
        iv("INV-9", "Zed", "5.00"),
    ]
    out = {(i.outcome, tuple(sorted(i.diffs))) for i in reconcile(left, right)}
    assert out == {
        ("match", ()),
        ("mismatch", ("total",)),
        ("missing_right", ()),
        ("missing_left", ()),
    }


def test_mismatch_reports_both_values() -> None:
    m = next(
        i
        for i in reconcile([iv("INV-2", "Bolt", "100.00")], [iv("INV-2", "Bolt", "110.00")])
        if i.outcome == "mismatch"
    )
    assert m.diffs["total"] == ("100.00", "110.00")


def test_rounding_is_not_a_difference() -> None:
    assert reconcile([iv("A", "x", "10.00")], [iv("A", "x", "10.01")])[0].outcome == "match"
    assert reconcile([iv("A", "x", "10.00")], [iv("A", "x", "10.02")])[0].outcome == "mismatch"


def test_missing_number_pairs_by_supplier_total_date() -> None:
    r = reconcile(
        [iv(None, "Acme Corp", "55.00", d="2026-03-04")],
        [iv("INV-7", "ACME Corp.", "55.00", d="2026-03-04")],
    )
    assert [i.outcome for i in r] == ["match"]


def test_fuzzy_needs_equal_total() -> None:
    r = reconcile(
        [iv(None, "Acme", "55.00", d="2026-03-04")], [iv("X", "Acme", "56.00", d="2026-03-04")]
    )
    assert sorted(i.outcome for i in r) == ["missing_left", "missing_right"]


def test_fuzzy_same_total_exact_supplier_different_date() -> None:
    r = reconcile(
        [iv(None, "Acme", "55.00", d="2026-03-04")], [iv("X", "Acme", "55.00", d="2026-03-09")]
    )
    assert r[0].outcome == "mismatch" and "invoice_date" in r[0].diffs


def test_null_on_one_side_is_not_a_difference() -> None:
    assert (
        reconcile([iv("A", "x", "10.00", tax=None)], [iv("A", "x", "10.00", tax="1.00")])[0].outcome
        == "match"
    )


def test_line_fields_only_when_both_have_lines() -> None:
    a = iv("A", "x", "10.00", line_amounts=[Decimal(5), Decimal(5)])
    assert reconcile([a], [iv("A", "x", "10.00")])[0].outcome == "match"
    b = iv("A", "x", "10.00", line_amounts=[Decimal(10)])
    assert set(reconcile([a], [b])[0].diffs) == {"line_count"}


def test_duplicate_number_on_one_side_is_reported() -> None:
    r = reconcile([iv("A", "x", "1.00"), iv("A", "x", "1.00")], [iv("A", "x", "1.00")])
    assert sorted(i.outcome for i in r) == ["match", "missing_right"]
    assert next(i for i in r if i.outcome == "missing_right").notes == ["duplicate_on_side"]


def test_greedy_highest_sim_wins_and_is_deterministic() -> None:
    left = [
        iv(None, "Acme Ltd", "9.00", d="2026-01-01"),
        iv(None, "Acme Ltd", "9.00", d="2026-01-02"),
    ]
    right = [iv("R", "Acme Ltd", "9.00", d="2026-01-02")]
    r = reconcile(left, right)
    assert r[0].outcome == "missing_right" and r[1].outcome == "match"
    assert [i.model_dump() for i in r] == [i.model_dump() for i in reconcile(left, right)]


def test_10k_vs_10k_is_fast() -> None:
    left, right = [], []
    for k in range(10_000):
        tot = f"{(k * 7919) % 5000 + 1}.00"  # many shared totals
        left.append(
            iv(
                f"N{k}" if k % 2 else None,
                f"Supplier {k % 300}",
                tot,
                d=f"2026-01-{k % 28 + 1:02d}",
            )
        )
        right.append(
            iv(
                f"N{k}" if k % 2 else None,
                f"supplier {k % 300}",
                tot,
                d=f"2026-01-{k % 28 + 1:02d}",
            )
        )
    t = time.perf_counter()
    r = reconcile(left, right)
    assert time.perf_counter() - t < 5
    assert sum(i.outcome in ("match", "mismatch") for i in r) >= 5000


def test_diff_money_uses_the_wire_format() -> None:
    """R46: diffs carry docintel.money.to_wire strings, not a fixed two decimals."""
    a = iv("A", "x", "12.3456", line_amounts=[Decimal("0.125")])
    b = iv("A", "x", "250.0000", line_amounts=[Decimal("1E+2")])
    df = reconcile([a], [b])[0].diffs
    assert df["total"] == ("12.3456", "250.00")
    assert df["line_sum"] == ("0.125", "100.00")
