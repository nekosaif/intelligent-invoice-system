from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest

from docintel.validation.rules import InvoiceValues, Issue, LineValues, needs_review, validate

OK = dict(
    invoice_number="INV-1",
    invoice_date=date(2026, 3, 4),
    supplier_name="Acme",
    customer_name="Bolt",
    subtotal=D("100.00"),
    tax=D("15.00"),
    total=D("115.00"),
    currency="USD",
)
META_HIGH: dict[str, dict[str, Any]] = {k: {"confidence": 0.95} for k in OK}
TODAY = date(2026, 12, 13)


def inv(**kw: object) -> InvoiceValues:
    return InvoiceValues(**kw)


def ln(q: float, price: str, amount: str) -> LineValues:
    return LineValues(quantity=D(str(q)), unit_price=D(price), amount=D(amount))


def v(
    i: InvoiceValues,
    lines: list[LineValues] | None = None,
    meta: Mapping[str, Mapping[str, Any]] = META_HIGH,
    *,
    doc_type: str = "invoice",
    flags: Iterable[str] = (),
) -> list[Issue]:
    return validate(
        i, lines or [], meta, doc_type=doc_type, today=TODAY, threshold=0.85, flags=flags
    )


def codes(issues: list[Issue]) -> list[str]:
    return sorted(i.code for i in issues)


def test_clean_invoice_has_no_issues() -> None:
    assert v(inv(**OK), [ln(2, "50.00", "100.00")]) == []


@pytest.mark.parametrize(
    "total,expected", [("115.01", []), ("115.02", []), ("115.05", ["totals_mismatch"])]
)
def test_totals_tolerance(total: str, expected: list[str]) -> None:
    assert codes(v(inv(**{**OK, "total": D(total)}))) == expected


def test_discount_invoice_keeps_values_and_warns() -> None:
    i = inv(**{**OK, "total": D("105.00")})
    issues = v(i)
    assert [(x.code, x.severity) for x in issues] == [("totals_mismatch", "warning")]
    assert i.total == D("105.00") and needs_review(issues)


@pytest.mark.parametrize(
    "qty,price,amount,bad",
    [(3, "9.99", "29.97", False), (3, "9.99", "29.98", False), (3, "9.99", "30.50", True)],
)
def test_line_arithmetic(qty: int, price: str, amount: str, bad: bool) -> None:
    assert ("line_amount_mismatch" in codes(v(inv(**OK), [ln(qty, price, amount)]))) is bad


def test_tax_inclusive_lines_are_info_only() -> None:
    issues = v(inv(**OK), [ln(1, "115.00", "115.00")])
    assert [(i.code, i.severity) for i in issues] == [("lines_tax_inclusive", "info")]
    assert not needs_review(issues)


def test_lines_sum_mismatch_and_tolerance() -> None:
    assert codes(v(inv(**OK), [ln(1, "90.00", "90.00")])) == ["lines_sum_mismatch"]
    assert v(inv(**OK), [ln(1, "100.01", "100.01")]) == []  # n=1: tolerance 0.01
    assert codes(v(inv(**OK), [ln(1, "100.05", "100.05")])) == ["lines_sum_mismatch"]
    ten = [ln(1, "10.01", "10.01")] * 10  # n=10: tolerance capped at 0.10; sum 100.10
    assert v(inv(**OK), ten) == []


def test_missing_fields() -> None:
    issues = v(inv(**{**OK, "invoice_number": None, "customer_name": None}))
    assert {(i.field, i.severity) for i in issues if i.code == "missing_field"} == {
        ("invoice_number", "error"),
        ("customer_name", "warning"),
    }


def test_negative_total() -> None:
    neg = {**OK, "subtotal": D("-100.00"), "tax": D("-15.00"), "total": D("-115.00")}
    assert "negative_amount" in codes(v(inv(**neg)))
    assert "negative_amount" not in codes(v(inv(**neg), doc_type="credit_note"))


def test_dates_and_currency() -> None:
    assert "date_in_future" in codes(v(inv(**{**OK, "invoice_date": date(2027, 1, 1)})))
    assert "date_in_future" not in codes(v(inv(**{**OK, "invoice_date": date(2026, 12, 14)})))
    assert "date_too_old" in codes(v(inv(**{**OK, "invoice_date": date(2010, 1, 1)})))
    assert "invalid_currency" in codes(v(inv(**{**OK, "currency": "DOLLARS"})))


def test_low_confidence_field_is_flagged() -> None:
    assert "low_confidence" in codes(v(inv(**OK), meta={**META_HIGH, "total": {"confidence": 0.5}}))


def test_meta_and_caller_flags() -> None:
    meta = {
        **META_HIGH,
        "invoice_date": {"confidence": 0.9, "notes": ["ambiguous_date"]},
        "tax": {"confidence": 0.9, "rejected": {"value": "9", "reason": "not_in_evidence"}},
    }
    issues = v(inv(**OK), meta=meta, flags=["uncertain_split", "suspicious_content", "bogus"])
    assert codes(issues) == [
        "ambiguous_date",
        "suspicious_content",
        "uncertain_split",
        "ungrounded_value",
    ]
    assert all(i.severity == "warning" for i in issues)


def test_ambiguous_date_from_notes_or_signals() -> None:
    for m in ({"notes": ["ambiguous_date"]}, {"signals": {"ambiguous": 1.0}}):
        issues = v(inv(**OK), meta={**META_HIGH, "invoice_date": {"confidence": 0.9, **m}})
        assert codes(issues) == ["ambiguous_date"]
    quiet = {**META_HIGH, "invoice_date": {"confidence": 0.9, "signals": {"ambiguous": 0.0}}}
    assert v(inv(**OK), meta=quiet) == []


def test_flags_accept_a_generator() -> None:
    issues = v(inv(**OK), flags=(f for f in ["low_quality_scan", "uncertain_split"]))
    assert codes(issues) == ["low_quality_scan", "uncertain_split"]


def test_null_supplier_and_null_amount_line() -> None:
    assert [(i.code, i.field) for i in v(inv(**{**OK, "supplier_name": None}))] == [
        ("missing_field", "supplier_name")
    ]
    lines = [ln(1, "60.00", "60.00"), LineValues(quantity=D(1), unit_price=D(40), amount=None)]
    assert v(inv(**OK), lines) == []  # sum check skipped: not every amount is present


@pytest.mark.parametrize(
    "n,total,bad",
    [(3, "100.03", False), (3, "100.04", True), (20, "100.10", False), (20, "100.11", True)],
)
def test_lines_sum_tolerance_boundaries(n: int, total: str, bad: bool) -> None:
    amounts = [D(total) / n] * n  # exact sum is `total`
    amounts[0] += D(total) - sum(amounts, D(0))
    rows = [LineValues(amount=a) for a in amounts]
    got = codes(v(inv(**{**OK, "subtotal": D("100.00"), "total": D("115.00")}), rows))
    assert ("lines_sum_mismatch" in got) is bad


def test_003_over_on_totals_and_lines() -> None:
    assert codes(v(inv(**{**OK, "total": D("115.03")}))) == ["totals_mismatch"]
    assert "line_amount_mismatch" in codes(v(inv(**OK), [ln(1, "10.00", "10.03")]))


def test_date_cutoff_and_lowercase_currency() -> None:
    assert "date_too_old" not in codes(v(inv(**{**OK, "invoice_date": date(2016, 12, 13)})))
    assert "date_too_old" in codes(v(inv(**{**OK, "invoice_date": date(2016, 12, 12)})))
    assert v(inv(**{**OK, "currency": "usd"})) == []


def d(x: str | None) -> D | None:
    return None if x is None else D(x)


_CASES = [
    # subtotal, tax, total, line amounts
    ("100", "15", "115", ["100"]),
    ("100", "15", "115", ["115"]),  # tax-inclusive
    ("100", "15", "115", ["90"]),  # mismatch
    ("100", "15", "115", ["60", None]),  # null amount: skipped
    ("100", "15", "115", ["60", "40.05"]),
    ("100", "15", "115", ["60", "40.02"]),
    ("100", "15", "120", ["100"]),
    ("100", None, "115", ["115"]),
    (None, None, "115", ["115"]),
    ("100", "15", "115", []),
    ("100", "0", "100", ["100"]),  # subtotal == total == sum
    ("100", None, "100", ["100"]),
]


@pytest.mark.parametrize("sub,tax,total,amts", _CASES)
def test_arith_agrees_with_confidence(sub, tax, total, amts) -> None:  # type: ignore[no-untyped-def]
    from docintel.ai.schema import LineItem
    from docintel.pipeline.confidence import arithmetic_ok
    from docintel.validation.arith import sum_matches_total, sum_verdict, totals_ok

    items = [
        LineItem.model_construct(
            evidence=[], description=None, quantity=None, unit_price=None, amount=d(a)
        )
        for a in amts
    ]
    inv_vals = {"subtotal": d(sub), "tax": d(tax), "total": d(total)}
    verdict = sum_verdict([d(a) for a in amts], d(sub), d(total))
    tot = totals_ok(d(sub), d(tax), d(total))
    # confidence.arithmetic_ok("subtotal"): totals check + (sum ok | skipped when tax-inclusive)
    exp_sub = [c for c in (tot, {"ok": True, "mismatch": False}.get(verdict)) if c is not None]
    assert arithmetic_ok("subtotal", inv_vals, items) == (all(exp_sub) if exp_sub else None)
    # arithmetic_ok("total"): totals check + tax-inclusive counts as a pass
    exp_tot = [
        c
        for c in (tot, True if sum_matches_total([d(a) for a in amts], d(total)) else None)
        if c is not None
    ]
    assert arithmetic_ok("total", inv_vals, items) == (all(exp_tot) if exp_tot else None)


# --- R53: issue details carry the numbers the UI writes sentences from -----------------------


def by_code(issues: list[Issue]) -> dict[str, Issue]:
    return {i.code: i for i in issues}


def test_issue_details_carry_the_numbers() -> None:
    meta = META_HIGH | {
        "supplier_name": {"confidence": 0.58},
        "customer_name": {"confidence": 0.95, "rejected": {"value": "X", "reason": "not_found"}},
    }
    got = by_code(
        v(
            inv(**{**OK, "total": D("115.05"), "invoice_date": date(2027, 1, 30)}),
            [ln(1, "50.00", "50.00"), ln(2, "25.00", "40.00")],
            meta,
        )
    )
    line = got["line_amount_mismatch"]
    assert line.field == "line_items[2].amount"  # 1-based until the caller maps positions
    assert line.details == {
        "position": 1,  # list index: validation.review.line_position maps it
        "quantity": "2.00",
        "unit_price": "25.00",
        "expected": "50.00",
        "actual": "40.00",
    }
    assert got["lines_sum_mismatch"].details == {"expected": "100.00", "actual": "90.00"}
    assert got["totals_mismatch"].details == {
        "subtotal": "100.00",
        "tax": "15.00",
        "expected": "115.00",
        "actual": "115.05",
    }
    assert got["low_confidence"].details == {"confidence": 0.58, "threshold": 0.85}
    assert got["ungrounded_value"].details == {"reason": "not_found"}
    assert got["date_in_future"].details == {"actual": "2027-01-30", "today": "2026-12-13"}


def test_more_issue_details() -> None:
    got = by_code(v(inv(**{**OK, "total": D("-5"), "subtotal": None, "tax": None})))
    assert got["negative_amount"].details == {"actual": "-5.00"}
    got = by_code(v(inv(**{**OK, "currency": "XYZ"})))
    assert got["invalid_currency"].details == {"actual": "XYZ"}
    got = by_code(v(inv(**{**OK, "invoice_date": date(2010, 1, 1)})))
    assert got["date_too_old"].details == {"actual": "2010-01-01", "cutoff": "2016-12-13"}
    sub = {**OK, "subtotal": D("85.00"), "tax": D("15.00"), "total": D("100.00")}
    got = by_code(v(inv(**sub), [ln(1, "100.00", "100.00")]))
    assert got["lines_tax_inclusive"].details == {"actual": "100.00", "total": "100.00"}


def test_line_position_maps_field_and_details() -> None:
    from docintel.validation.review import line_position

    [issue] = [
        i for i in v(inv(**OK), [ln(1, "100", "100"), ln(2, "5", "1")]) if i.field != "line_items"
    ]
    mapped = line_position(issue, [{"position": 4}, {"position": 9}])
    assert mapped.field == "line_items[9].amount" and mapped.details["position"] == 9
    assert mapped.details["expected"] == "10.00" and mapped.message.startswith("line 9:")


# I1 (Fable final review A): a line cell grounding refused raises one ungrounded_value warning
# per document, so the invoice goes to review. Routing only: the lines and values are untouched.
def test_refused_line_cells_raise_one_warning() -> None:
    lines = [ln(2, "50.00", "100.00"), LineValues(quantity=D(1), unit_price=D("5.00"))]
    before = [x.model_copy() for x in lines]
    notes = {
        1: ["description:not_visible"],
        2: ["amount:ungrounded:not_in_evidence", "arith_fail"],
    }
    got = validate(
        inv(**OK), lines, META_HIGH, doc_type="invoice", today=TODAY, threshold=0.85,
        line_notes=notes,
    )  # fmt: skip
    assert codes(got) == ["ungrounded_value"] and needs_review(got)
    issue = got[0]
    assert (issue.severity, issue.field) == ("warning", "line_items")
    assert issue.details == {
        "cells": [
            {"position": 1, "column": "description", "reason": "not_visible"},
            {"position": 2, "column": "amount", "reason": "not_in_evidence"},
        ]
    }
    assert lines == before  # validate never changes a value


def test_line_notes_that_are_not_refusals_raise_nothing() -> None:
    got = validate(
        inv(**OK), [ln(2, "50.00", "100.00")], META_HIGH, doc_type="invoice", today=TODAY,
        threshold=0.85, line_notes={1: ["grounding_off"], 2: []},
    )  # fmt: skip
    assert got == []
