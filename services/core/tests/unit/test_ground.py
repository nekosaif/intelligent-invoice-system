import re
import statistics
import time
from datetime import date
from decimal import Decimal

import pytest

from docintel.ai.schema import DateField, LineItem, NumField, StrField
from docintel.pipeline.ground import (
    Grounded,
    ground_field,
    ground_line_item,
    normalize_currency,
    normalize_number,
    normalize_supplier,
    parse_amounts,
    parse_dates,
)
from docintel.types import Line, Span


def line(text: str, conf: float = 0.9, lid: str = "p1l1") -> Line:
    """One span per whitespace-separated word; x runs 10 px per character."""
    spans = [
        Span(text=m.group(), bbox=(10.0 * m.start(), 100.0, 10.0 * m.end(), 120.0), conf=conf)
        for m in re.finditer(r"\S+", text)
    ]
    return Line(id=lid, text=text, bbox=(0.0, 100.0, 10.0 * len(text), 120.0), spans=spans)


def num(value: float | None, *ev: str) -> NumField:
    return NumField(raw_text=None if value is None else str(value), evidence=list(ev), value=value)


def txt(value: str | None, *ev: str, raw: str | None = None) -> StrField:
    return StrField(raw_text=raw if raw is not None else value, evidence=list(ev), value=value)


def dt(value: str | None, *ev: str) -> DateField:
    return DateField(raw_text=value, evidence=list(ev), value=value)


# ---------------------------------------------------------------- brief tests


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Total 1,234.56", ["1234.56"]),
        ("Gesamt 1.234,56 EUR", ["1234.56"]),
        ("1 234,56", ["1234.56"]),
        ("(45.00)", ["-45.00"]),
        ("-45.00", ["-45.00"]),
        ("$1,000", ["1000"]),
        ("Qty 3 x 9.99 = 29.97", ["3", "9.99", "29.97"]),
    ],
)
def test_parse_amounts(text: str, expected: list[str]) -> None:
    assert parse_amounts(text) == [Decimal(e) for e in expected]


def test_date_ambiguity() -> None:
    assert parse_dates("03/04/2026") == [(date(2026, 4, 3), True), (date(2026, 3, 4), True)]
    assert parse_dates("13/04/2026") == [(date(2026, 4, 13), False)]
    assert parse_dates("4 March 2026") == [(date(2026, 3, 4), False)]


def test_value_not_in_cited_line_is_nulled() -> None:
    g = ground_field(
        "total",
        NumField(raw_text="999.00", evidence=["p1l9"], value=999.0),
        {"p1l9": line("Total 123.45")},
        "ocr",
    )
    assert g.value is None and g.status == "ungrounded"
    assert g.rejected == {"value": "999.0", "reason": "not_in_evidence"}


def test_unknown_line_id_is_ungrounded() -> None:
    g = ground_field("total", NumField(raw_text="1", evidence=["p9l9"], value=1.0), {}, "ocr")
    assert g.status == "ungrounded" and g.rejected == {"value": "1.0", "reason": "unknown_line"}


def test_exact_and_fuzzy_text() -> None:
    exact = ground_field(
        "supplier_name",
        StrField(raw_text="ACME Corp.", evidence=["p1l1"], value="ACME Corp."),
        {"p1l1": line("ACME CORP")},
        "ocr",
    )
    fuzzy = ground_field(
        "supplier_name",
        StrField(raw_text="ACME Corp", evidence=["p1l1"], value="ACME Corp"),
        {"p1l1": line("ACME C0rp")},
        "ocr",
    )
    assert exact.status == "exact" and fuzzy.status == "fuzzy" and fuzzy.score >= 0.90


def test_symbol_currency_is_inferred() -> None:
    g = ground_field(
        "currency",
        StrField(raw_text="$", evidence=["p1l9"], value="USD"),
        {"p1l9": line("Total $123.45")},
        "ocr",
    )
    assert (g.value, g.status) == ("USD", "inferred")


def test_null_value_is_absent_not_ungrounded() -> None:
    g = ground_field("tax", NumField(raw_text=None, evidence=[], value=None), {}, "ocr")
    assert g.status == "absent" and g.value is None and g.rejected is None


def test_supplier_normal_form() -> None:
    assert normalize_supplier("Acme Corp., Ltd.") == "acme"


def test_number_normal_form() -> None:
    assert normalize_number("inv-10 01") == "INV1001"


# ---------------------------------------------------------------- amounts


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1.234", ["1234"]),  # single separator + exactly 3 digits groups thousands
        ("1,234", ["1234"]),
        ("1.5", ["1.5"]),
        ("12,5", ["12.5"]),
        ("0.125", ["0.125"]),  # a zero integer part cannot be grouped thousands
        ("0,0125", ["0.0125"]),
        ("9.9999", ["9.9999"]),  # 4+ digits after one separator cannot be thousands
        ("1,234,567.89", ["1234567.89"]),
        ("1.234.567,89", ["1234567.89"]),
        ("1.234.567", ["1234567"]),
        ("1,23,456.78", ["123456.78"]),  # Indian grouping
        ("1'234.56", ["1234.56"]),  # Swiss
        ("1\u2019234.56", ["1234.56"]),
        ("1\u00a0234,56", ["1234.56"]),
        ("1\u202f234,56", ["1234.56"]),
        ("1 234 567,00", ["1234567.00"]),
        ("45.00-", ["-45.00"]),  # trailing minus
        ("\u221245.00", ["-45.00"]),  # U+2212 minus sign
        ("-$45.00", ["-45.00"]),
        ("$-45.00", ["-45.00"]),
        ("($1,234.50)", ["-1234.50"]),
        ("EUR1.234,56", ["1234.56"]),
        ("RM.12.50", ["12.50"]),  # leading separator stripped
        ("RM12.50", ["12.50"]),
        ("€ 99,95", ["99.95"]),
        ("Total: 45.00.", ["45.00"]),
        ("INV-45", ["45"]),  # hyphen after a letter is not a minus
        ("2026-12-13", []),  # hyphen-chained digits and dates are never amounts
        ("Call 555-123-4567", []),
        ("Date 03/04/2026 Total 45.00", ["45.00"]),
        ("4 March 2026", []),
        ("Total .50", ["0.50"]),  # leading-dot decimal
        ("$.99", ["0.99"]),
        ("Tax (VAT 12.00)", ["12.00"]),  # letters inside parentheses are a label, not a credit
        ("Total EUR 40.00 (USD 45.00)", ["40.00", "45.00"]),
        ("(GST 5.00)", ["5.00"]),
        ("Shipping (UPS 12.50)", ["12.50"]),
        ("Deposit (A 5.00)", ["5.00"]),
        ("(\u20ac45.00)", ["-45.00"]),
        ("(USD $45.00)", ["-45.00"]),
        ("Total EUR 40.00 (45.00 USD)", ["40.00", "45.00"]),  # trailing code: a conversion
        ("Items (3)", ["3"]),  # parenthesised integer is a count, not accounting negative
        ("12.03.2026", []),  # malformed grouping is never merged
        ("VAT 20% 40.00", ["40.00"]),  # percentages are never amounts
        ("9.99, 10.00", ["9.99", "10.00"]),
        ("", []),
    ],
)
def test_parse_amount_formats(text: str, expected: list[str]) -> None:
    got = parse_amounts(text)
    assert got == [Decimal(e) for e in expected]
    assert [str(g) for g in got] == [str(Decimal(e)) for e in expected]  # sign and scale too


def test_space_grouping_needs_groups_of_three() -> None:
    assert parse_amounts("Qty 12 1234.00") == [Decimal(12), Decimal("1234.00")]
    assert parse_amounts("2026 123") == [Decimal(2026), Decimal(123)]


# ---------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-04-03", date(2026, 4, 3)),
        ("2026/04/03", date(2026, 4, 3)),
        ("2026.4.3", date(2026, 4, 3)),
        ("25.04.2026", date(2026, 4, 25)),
        ("04/25/2026", date(2026, 4, 25)),  # second part > 12: month first
        ("4th March 2026", date(2026, 3, 4)),
        ("March 4, 2026", date(2026, 3, 4)),
        ("Mar. 4th 2026", date(2026, 3, 4)),
        ("4-Mar-2026", date(2026, 3, 4)),
        ("1st Sept 2026", date(2026, 9, 1)),
        ("4. März 2026", date(2026, 3, 4)),
        ("4 Maerz 2026", date(2026, 3, 4)),
        ("3. Okt. 2026", date(2026, 10, 3)),
        ("15 Dezember 2025", date(2025, 12, 15)),
        ("1er janvier 2026", date(2026, 1, 1)),
        ("4 févr. 2026", date(2026, 2, 4)),
        ("12 décembre 2025", date(2025, 12, 12)),
        ("12 aout 2025", date(2025, 8, 12)),
        ("Invoice date: Monday, 2 February 2026", date(2026, 2, 2)),
        ("05/05/2026", date(2026, 5, 5)),  # equal parts: one reading, not ambiguous
    ],
)
def test_date_formats(text: str, expected: date) -> None:
    assert parse_dates(text) == [(expected, False)]


def test_two_digit_years_are_always_20xx() -> None:  # as the extract prompt says
    assert parse_dates("25.04.26") == [(date(2026, 4, 25), False)]
    assert parse_dates("25.04.98") == [(date(2098, 4, 25), False)]
    assert parse_dates("4 Mar 28") == [(date(2028, 3, 4), False)]
    g = ground_field("invoice_date", dt("2028-03-04", "p1l1"), {"p1l1": line("04/03/28")}, "ocr")
    assert g.status == "exact" and {"ambiguous_date", "two_digit_year"} <= set(g.notes)


@pytest.mark.parametrize(
    "text",
    ["31/02/2026", "2026-13-01", "112/04/2026", "03/04/20261", "Invoice 12345", "Mayor 4 2026"],
)
def test_no_date_invented(text: str) -> None:
    assert parse_dates(text) == []


def test_ambiguous_date_keeps_model_reading_and_notes_it() -> None:
    lines = {"p1l2": line("Date: 03/04/2026", lid="p1l2")}
    for value in ("2026-04-03", "2026-03-04"):
        g = ground_field("invoice_date", dt(value, "p1l2"), lines, "ocr")
        assert g.value == date.fromisoformat(value) and g.status == "exact"
        assert "ambiguous_date" in g.notes


def test_dotted_dates_are_day_first() -> None:
    """Live run (fix round 1, D): 02.07.2025 on a German invoice was noted ambiguous_date."""
    assert parse_dates("Datum: 02.07.2025") == [(date(2025, 7, 2), False)]
    g = ground_field("invoice_date", dt("2025-07-02", "p1l2"), {"p1l2": line("02.07.2025")}, "ocr")
    assert g.status == "exact" and "ambiguous_date" not in g.notes
    wrong = ground_field(
        "invoice_date", dt("2025-02-07", "p1l2"), {"p1l2": line("02.07.2025")}, "ocr"
    )
    assert wrong.value is None  # month-first is not a reading of a dotted date


def test_unambiguous_date_wrong_reading_is_rejected() -> None:
    g = ground_field("invoice_date", dt("2026-01-13", "p1l2"), {"p1l2": line("13/01/2026")}, "ocr")
    assert g.status == "exact" and g.notes == []
    bad = ground_field(
        "invoice_date", dt("2026-04-13", "p1l2"), {"p1l2": line("13/01/2026")}, "ocr"
    )
    assert bad.value is None and bad.rejected == {
        "value": "2026-04-13",
        "reason": "not_in_evidence",
    }


def test_two_digit_year_is_noted() -> None:
    g = ground_field("invoice_date", dt("2026-04-25", "p1l2"), {"p1l2": line("25.04.26")}, "ocr")
    assert g.status == "exact" and "two_digit_year" in g.notes


# ---------------------------------------------------------------- currency


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("EUR", ("EUR", False)),
        ("usd", ("USD", False)),
        ("CAD $", ("CAD", False)),
        ("€", ("EUR", True)),
        ("£", ("GBP", True)),
        ("₹", ("INR", True)),
        ("$", ("USD", True)),
        ("US$", ("USD", False)),
        ("C$", ("CAD", True)),
        ("A$", ("AUD", True)),
        ("CA$", ("CAD", False)),
        ("AU$", ("AUD", False)),
        ("HK$", ("HKD", False)),
        ("¥", (None, True)),
        ("￥", (None, True)),
        ("kr", (None, True)),
        ("Kr.", (None, True)),
        ("NZ$", (None, True)),  # unknown dollar prefix: ambiguous, never USD
        ("R$", ("BRL", True)),
        ("CAD$", ("CAD", False)),
        ("Total", (None, False)),
        ("XYZ", (None, False)),
    ],
)
def test_normalize_currency(raw: str, expected: tuple[str | None, bool]) -> None:
    assert normalize_currency(raw) == expected


def test_currency_grounding() -> None:
    lines = {
        "p1l1": line("Total EUR 1.234,56", lid="p1l1"),
        "p1l2": line("Total C$ 100.00", lid="p1l2"),
        "p1l3": line("Summe ¥ 5000", lid="p1l3"),
        "p1l4": line("Amount due US$ 12.00", lid="p1l4"),
        "p1l5": line("ALL PRICES NET", lid="p1l5"),
    }
    eur = ground_field("currency", txt("EUR", "p1l1"), lines, "ocr")
    assert (eur.value, eur.status) == ("EUR", "exact")
    assert eur.evidence[0]["bbox"] == [60.0, 100.0, 90.0, 120.0]  # the "EUR" span only
    cad = ground_field("currency", txt("CAD", "p1l2", raw="C$"), lines, "ocr")
    assert (cad.value, cad.status) == ("CAD", "inferred")
    # "$" inside "C$" is not a bare dollar
    usd = ground_field("currency", txt("USD", "p1l2", raw="$"), lines, "ocr")
    assert usd.status == "ungrounded" and usd.rejected is not None
    jpy = ground_field("currency", txt("JPY", "p1l3", raw="¥"), lines, "ocr")
    assert jpy.rejected == {"value": "JPY", "reason": "ambiguous_symbol"}
    us = ground_field("currency", txt("USD", "p1l4", raw="US$"), lines, "ocr")
    assert (us.value, us.status) == ("USD", "exact")
    # a valid-ISO English word is not a printed currency unless the model claims exactly it
    assert ground_field("currency", txt("EUR", "p1l5"), lines, "ocr").status == "ungrounded"


def test_currency_code_case_and_conversion_lines() -> None:
    def cur(value: str, text: str, raw: str | None = None) -> str:
        return ground_field(
            "currency", txt(value, "p1l1", raw=raw), {"p1l1": line(text)}, "ocr"
        ).status

    assert cur("TRY", "Try our new plan") == "ungrounded"
    assert cur("ALL", "all items") == "ungrounded"
    assert cur("USD", "100 usd") == "exact"
    assert cur("EUR", "Total \u20ac100.00 (approx. USD 108.50)", raw="\u20ac") == "inferred"
    assert cur("GBP", "Total \u00a3100.00 = EUR 115.00", raw="\u00a3") == "inferred"
    assert cur("USD", "CAD $100", raw="$") == "ungrounded"
    assert cur("USD", "$100 (CAD)", raw="$") == "ungrounded"


def test_currency_contradicting_symbol_is_ungrounded() -> None:
    lines = {"p1l9": line("Total $123.45", lid="p1l9")}
    g = ground_field("currency", txt("CAD", "p1l9", raw="$"), lines, "ocr")
    assert g.value is None and g.rejected == {"value": "CAD", "reason": "not_in_evidence"}


def test_currency_invalid_code() -> None:
    lines = {"p1l9": line("Total $123.45", lid="p1l9")}
    for bad in ("Dollar", "XYZ", "usd"):
        g = ground_field("currency", txt(bad, "p1l9", raw="$"), lines, "ocr")
        assert g.rejected == {"value": bad, "reason": "invalid_value"}


def test_currency_code_must_be_printed_word() -> None:
    lines = {"p1l1": line("EURO-STAR GmbH", lid="p1l1")}
    assert ground_field("currency", txt("EUR", "p1l1"), lines, "ocr").status == "ungrounded"


# ---------------------------------------------------------------- numbers


def test_sign_rules() -> None:
    lines = {"p1l1": line("Credit (45.00)"), "p1l2": line("Total 45.00", lid="p1l2")}
    assert ground_field("total", num(-45.0, "p1l1"), lines, "ocr").value == Decimal("-45.0")
    assert ground_field("total", num(45.0, "p1l1"), lines, "ocr").status == "ungrounded"
    assert ground_field("total", num(-45.0, "p1l2"), lines, "ocr").status == "ungrounded"


def test_amount_two_decimal_tolerance_but_unit_price_exact() -> None:
    lines = {"p1l1": line("Total 29.97"), "p1l2": line("Unit 0.1250", lid="p1l2")}
    assert ground_field("total", num(29.970000001, "p1l1"), lines, "ocr").status == "exact"
    assert ground_field("total", num(29.98, "p1l1"), lines, "ocr").status == "ungrounded"
    assert ground_field("unit_price", num(0.125, "p1l2"), lines, "ocr").status == "exact"
    assert ground_field("unit_price", num(0.13, "p1l2"), lines, "ocr").status == "ungrounded"


def test_unit_price_uses_the_money_separator_rules() -> None:
    # R40: a lone separator before exactly three digits is a thousands mark for unit prices too.
    lines = {"p1l1": line("Unit 1.234"), "p1l2": line("@ 23.000", lid="p1l2")}
    assert ground_field("unit_price", num(1234.0, "p1l1"), lines, "ocr").status == "exact"
    assert ground_field("unit_price", num(1.234, "p1l1"), lines, "ocr").status == "ungrounded"
    assert ground_field("unit_price", num(23000.0, "p1l2"), lines, "ocr").status == "exact"
    assert ground_field("unit_price", num(23.0, "p1l2"), lines, "ocr").status == "ungrounded"
    assert ground_field("total", num(1.23, "p1l1"), lines, "ocr").status == "ungrounded"


def test_unit_price_three_decimals_only_when_printed_unambiguously() -> None:
    lines = {
        "p1l1": line("Unit 0.1250"),  # 4 fraction digits: never a thousands group
        "p1l2": line("Unit 1,234.567", lid="p1l2"),  # mixed separators: "." is the decimal mark
    }
    assert ground_field("unit_price", num(0.125, "p1l1"), lines, "ocr").status == "exact"
    assert ground_field("unit_price", num(1234.567, "p1l2"), lines, "ocr").status == "exact"
    # 1.234 is not the printed number 1234.567, so it does not ground (choice, task 14b)
    assert ground_field("unit_price", num(1.234, "p1l2"), lines, "ocr").status == "ungrounded"


def test_line_item_unit_price_on_dot_thousands_receipt() -> None:
    rows = {"p1l7": line("Es Teh 2 @23.000 46.000", lid="p1l7")}
    it = LineItem(evidence=["p1l7"], description="Es Teh", quantity=2, unit_price=23.0,
                  amount=46000)  # fmt: skip
    out, notes = ground_line_item(it, rows)
    assert out is not None and out.unit_price is None and out.amount == Decimal("46000.00")
    assert notes == ["unit_price:ungrounded:not_in_evidence"]


def test_number_inside_longer_number_does_not_ground() -> None:
    lines = {"p1l1": line("Ref 11234.567")}
    assert ground_field("total", num(1234.56, "p1l1"), lines, "ocr").status == "ungrounded"
    assert ground_field("total", num(234.0, "p1l1"), lines, "ocr").status == "ungrounded"


def test_percentage_does_not_ground_tax() -> None:
    lines = {"p1l1": line("VAT 20%")}
    assert ground_field("tax", num(20.0, "p1l1"), lines, "ocr").status == "ungrounded"


def test_header_total_never_uses_split_reading() -> None:
    lines = {"p1l1": line("Total 1 234,56")}
    assert ground_field("total", num(1234.56, "p1l1"), lines, "ocr").status == "exact"
    assert ground_field("total", num(234.56, "p1l1"), lines, "ocr").status == "ungrounded"


def test_overlong_numbers_null_instead_of_raising() -> None:
    lines = {"p1l1": line("Ref 123456789012345678901234567890 Total 5.00")}
    assert ground_field("total", num(5.0, "p1l1"), lines, "ocr").status == "exact"
    assert ground_field("total", num(1e30, "p1l1"), lines, "ocr").status == "ungrounded"


def test_bare_dollar_does_not_infer_beside_another_printed_code() -> None:
    for text in ("Total CAD $100.00", "$100.00 AUD"):
        g = ground_field("currency", txt("USD", "p1l1", raw="$"), {"p1l1": line(text)}, "ocr")
        assert g.rejected == {"value": "USD", "reason": "not_in_evidence"}, text


@pytest.mark.parametrize(
    "printed",
    [
        "Date 13/12/2026 150.00",
        "Paid 2026-12-13 150.00",
        "Due 4 March 2026 150.00",
        "Size 10-12 150.00",
        "Ref 2024-11 150.00",
    ],
)
def test_amount_after_date_or_hyphen_chain_grounds(printed: str) -> None:
    g = ground_field("total", num(150.0, "p1l1"), {"p1l1": line(printed)}, "ocr")
    assert (g.status, g.value) == ("exact", Decimal("150.00")), printed


def test_decimal_after_month_name_is_not_a_year() -> None:
    assert parse_dates("Pack 4 May 12.50") == []
    g = ground_field("amount", num(12.5, "p1l1"), {"p1l1": line("Pack 4 May 12.50")}, "ocr")
    assert (g.status, g.value) == ("exact", Decimal("12.50"))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Mar 4,2026", date(2026, 3, 4)),  # OCR drops the space after the comma
        ("Due May 12,2026", date(2026, 5, 12)),
        ("March 4,2026", date(2026, 3, 4)),
        ("Mar.4,2026", date(2026, 3, 4)),
    ],
)
def test_month_first_without_space_is_a_date(text: str, expected: date) -> None:
    assert parse_dates(text) == [(expected, False)]


def test_month_first_date_is_never_an_amount() -> None:
    assert parse_amounts("Due May 12,2026 150.00") == [Decimal("150.00")]
    lines = {"p1l1": line("Mar 4,2026 Total 150.00")}
    assert ground_field("total", num(4.2026, "p1l1"), lines, "ocr").status == "ungrounded"
    assert ground_field("total", num(150.0, "p1l1"), lines, "ocr").status == "exact"


@pytest.mark.parametrize("text", ["Pack 4 May 12.50", "May 12.50", "May 12,26"])
def test_decimal_after_month_stays_an_amount(text: str) -> None:
    assert parse_dates(text) == []
    value = 12.5 if "12.50" in text else 12.26
    g = ground_field("amount", num(value, "p1l1"), {"p1l1": line(text)}, "ocr")
    assert g.status == "exact", text


def test_equal_matches_prefer_last_cited_line_then_rightmost() -> None:
    lines = {
        "p2l1": line("Total amount due now 100.0012", lid="p2l1"),
        "p1l1": line("Sub 100.0049 Total 100.00", lid="p1l1"),
    }
    g = ground_field("total", num(100.0, "p2l1", "p1l1"), lines, "ocr")
    assert str(g.value) == "100.00"  # last cited line, rightmost on it; not the largest offset
    assert [e["line_id"] for e in g.evidence] == ["p2l1", "p1l1"]


def test_paren_label_is_not_a_credit() -> None:
    lines = {"p1l1": line("Tax (VAT 12.00)")}
    g = ground_field("tax", num(12.0, "p1l1"), lines, "ocr")
    assert (g.status, g.value) == ("exact", Decimal("12.00"))
    assert ground_field("tax", num(-12.0, "p1l1"), lines, "ocr").status == "ungrounded"


def test_money_returns_printed_precision_as_decimal() -> None:
    lines = {"p1l1": line("Total 29.97"), "p1l2": line("Unit 0.1250", lid="p1l2")}
    for v in (29.974, 29.970000001, 29.97):
        g = ground_field("total", num(v, "p1l1"), lines, "ocr")
        assert type(g.value) is Decimal and str(g.value) == "29.97", v
    fuel = ground_field(
        "amount", num(12.3456, "p1l3"), {"p1l3": line("Fuel 12.3456", lid="p1l3")}, "ocr"
    )
    assert str(fuel.value) == "12.3456"  # NUMERIC(18,4): printed precision kept
    zero = ground_field("tax", num(0.0, "p1l4"), {"p1l4": line("VAT -0.00", lid="p1l4")}, "ocr")
    assert str(zero.value) == "0.00"
    u = ground_field("unit_price", num(0.125, "p1l2"), lines, "ocr")
    assert type(u.value) is Decimal and u.value == Decimal("0.125")


def test_long_digit_lines_are_linear() -> None:
    cases = (("1234567890", "1234567890" * 400), ("1" * 50, "1" * 5000), ("a" * 400, "a" * 40000))
    for value, printed in cases:
        lines = {"p1l1": line(printed)}
        for name in ("invoice_number", "customer_name"):
            times = []
            for _ in range(5):
                t0 = time.perf_counter()
                g = ground_field(name, txt(value, "p1l1"), lines, "ocr")
                times.append(time.perf_counter() - t0)
            assert g.status == "ungrounded", name
            # Median of 5 under 250 ms: the quadratic version took > 2 s; load spikes do not flake.
            assert statistics.median(times) < 0.25, (name, times)


def test_empty_evidence_is_ungrounded() -> None:
    g = ground_field("total", num(5.0), {"p1l1": line("5.00")}, "ocr")
    assert g.rejected == {"value": "5.0", "reason": "not_in_evidence"}


def test_any_unknown_cited_line_is_ungrounded() -> None:
    g = ground_field("total", num(5.0, "p1l1", "p7l7"), {"p1l1": line("5.00")}, "ocr")
    assert g.rejected == {"value": "5.0", "reason": "unknown_line"}


# ---------------------------------------------------------------- text


@pytest.mark.parametrize(
    "value,printed",
    [
        ("12345", "Total 123.45"),  # digits joined across a decimal point
        ("1234", "Invoice No 12345"),  # prefix of a longer number
        ("2345", "Invoice No 12345"),  # suffix of a longer number
        ("INV-0010234", "Invoice INV-0010284"),  # one digit off: fuzzy must not save it
        ("Studio 54", "Studio 55 Ltd"),
        ("ACME Corporation International", "ACME"),  # value longer than the text
        ("AB", "ABC Trading"),  # tiny strings: whole token only
        ("A1", "A12"),
        ("---", "--- Total ---"),  # no alphanumerics
        ("INV-100", "Invoice INV-100A"),  # whole words only, at any length
        ("2026-AB", "2026-ABC"),
        ("ABCDEF", "ABCDEFG"),
        ("Acme", "Acmeco Industries"),
        ("INV-100", "INV-100/2026"),  # an invoice number never stops inside a longer one
        ("INV-100", "INV-100-A"),
        ("INV-2026", "INV-2026-0042"),
        ("ABCDEFGHIJ", "ABCDEFGHIK"),  # invoice numbers: no fuzzy on edit distance
        ("ABCDEFGHIJ", "ABCDEXGHIJ"),
        ("150", "See also terms"),  # OCR fold alone must never turn words into digits
        ("115", "Payment details"),
        ("111", "Bill to"),
        ("1551", "Commission invoice"),
    ],
)
def test_text_does_not_ground(value: str, printed: str) -> None:
    g = ground_field("invoice_number", txt(value, "p1l1"), {"p1l1": line(printed)}, "ocr")
    assert g.status == "ungrounded" and g.value is None, (value, printed)


@pytest.mark.parametrize(
    "value,printed",
    [
        ("INV-1001", "Invoice No: INV 1001"),
        ("12345", "Invoice No 12345 Date"),
        ("AB", "Customer: AB"),
        ("Müller GmbH", "MÜLLER GMBH"),
        ("2026.001", "No. 2026.001"),
        ("ACME Corp.", "ACME CORP"),
        ("Café", "Cafe"),  # accents folded
        ("Cafe", "CAFÉ"),
        ("INV1001", "INV-1001"),
        ("INV-100", "Invoice INV-100:"),
        ("INV-100", "Invoice INV-100."),
        ("INV-100", "INV-100 dated 4 March"),
    ],
)
def test_text_grounds_exactly(value: str, printed: str) -> None:
    g = ground_field("invoice_number", txt(value, "p1l1"), {"p1l1": line(printed)}, "ocr")
    assert (g.status, g.value, g.score) == ("exact", value, 1.0)


def test_fuzzy_tolerates_ocr_confusions_only() -> None:
    lines = {"p1l1": line("Bill to: Northwind Traders")}
    g = ground_field("customer_name", txt("Northwind Tradets", "p1l1"), lines, "ocr")
    assert g.status == "fuzzy" and 0.90 <= g.score < 1.0
    g2 = ground_field("invoice_number", txt("INV-1O01", "p1l1"), {"p1l1": line("INV-1001")}, "ocr")
    assert g2.status == "fuzzy"


@pytest.mark.parametrize(
    "value,printed",
    [
        ("ACME Corp", "ACMECORP"),
        ("Northwind Traders", "Bill to: NorthwindTraders Ltd"),
        ("Acme Inc", "Acmeinc Industries"),
    ],
)
def test_merged_ocr_words_ground_as_fuzzy(value: str, printed: str) -> None:
    g = ground_field("supplier_name", txt(value, "p1l1"), {"p1l1": line(printed)}, "ocr")
    assert (g.status, g.score, g.value) == ("fuzzy", 0.9, value)


def test_text_wrapped_over_two_cited_lines() -> None:
    lines = {"p1l1": line("Acme Industrial", lid="p1l1"), "p1l2": line("Supplies Ltd", lid="p1l2")}
    g = ground_field(
        "supplier_name", txt("Acme Industrial Supplies Ltd", "p1l1", "p1l2"), lines, "ocr"
    )
    assert g.status == "exact" and [e["line_id"] for e in g.evidence] == ["p1l1", "p1l2"]


# ---------------------------------------------------------------- evidence boxes and confidence


def test_evidence_is_the_matched_spans_not_the_line() -> None:
    ln = Line(
        id="p2l5",
        text="Total due 1,234.56",
        bbox=(0.0, 10.0, 500.0, 30.0),
        spans=[
            Span(text="Total", bbox=(0.0, 10.0, 50.0, 30.0), conf=0.99),
            Span(text="due", bbox=(60.0, 10.0, 90.0, 30.0), conf=0.99),
            Span(text="1,234.56", bbox=(300.0, 12.0, 380.0, 28.0), conf=0.70),
        ],
    )
    g = ground_field("total", num(1234.56, "p2l5"), {"p2l5": ln}, "ocr")
    assert g.evidence == [{"line_id": "p2l5", "page_no": 2, "bbox": [300.0, 12.0, 380.0, 28.0]}]
    assert g.ocr_conf == pytest.approx(0.70)
    assert ground_field("total", num(1234.56, "p2l5"), {"p2l5": ln}, "text_layer").ocr_conf == 1.0
    assert ground_field("total", num(1234.56, "p2l5"), {"p2l5": ln}, "sheet").ocr_conf == 1.0


def test_repeated_value_prefers_rightmost_occurrence() -> None:
    g = ground_field("total", num(10.0, "p1l1"), {"p1l1": line("Sub 10.00 Total 10.00")}, "ocr")
    assert g.evidence[0]["bbox"] == [160.0, 100.0, 210.0, 120.0]


def test_multi_span_match_unions_boxes() -> None:
    g = ground_field(
        "supplier_name", txt("ACME Corp", "p1l1"), {"p1l1": line("Seller ACME Corp", 0.8)}, "ocr"
    )
    assert g.evidence[0]["bbox"] == [70.0, 100.0, 160.0, 120.0]
    assert g.ocr_conf == pytest.approx(0.8)


def test_unmappable_spans_fall_back_to_line_box() -> None:
    ln = Line(
        id="p1l1",
        text="Total 10.00",
        bbox=(0.0, 0.0, 99.0, 9.0),
        spans=[Span(text="T0tal", bbox=(0.0, 0.0, 5.0, 5.0), conf=0.5)],
    )
    g = ground_field("total", num(10.0, "p1l1"), {"p1l1": ln}, "ocr")
    assert g.evidence == [{"line_id": "p1l1", "page_no": 1, "bbox": [0.0, 0.0, 99.0, 9.0]}]
    assert g.ocr_conf == pytest.approx(0.5)


# ---------------------------------------------------------------- line items


def item(
    desc: str | None, qty: float | None, price: float | None, amount: float | None
) -> LineItem:
    return LineItem(
        evidence=["p1l7"], description=desc, quantity=qty, unit_price=price, amount=amount
    )


ROW = {"p1l7": line("Widget blue   2   150.00   300.00", lid="p1l7")}


def test_line_item_all_cells_ground() -> None:
    out, notes = ground_line_item(item("Widget blue", 2, 150.0, 300.0), ROW)
    assert out == item("Widget blue", 2, 150.0, 300.0) and notes == []


def test_line_item_single_space_columns_still_ground() -> None:
    rows = {"p1l7": line("Widget 2 150.00 300.00", lid="p1l7")}
    out, notes = ground_line_item(item("Widget", 2, 150.0, 300.0), rows)
    assert out == item("Widget", 2, 150.0, 300.0) and notes == []


def test_line_item_cells_come_back_as_decimal() -> None:
    out, _ = ground_line_item(item("Widget blue", 2, 150.0, 299.996), ROW)
    assert out is not None
    assert all(type(c) is Decimal for c in (out.quantity, out.unit_price, out.amount))
    assert str(out.amount) == "300.00" and out.quantity == Decimal("2.0")
    back = LineItem.model_validate_json(out.model_dump_json(warnings="error"))
    assert back == out and str(back.amount) == "300.00" and type(back.unit_price) is Decimal


def test_line_item_ungrounded_cell_is_nulled_and_noted() -> None:
    out, notes = ground_line_item(item("Widget blue", 3, 150.0, 300.0), ROW)
    assert out == item("Widget blue", None, 150.0, 300.0)
    assert notes == ["quantity:ungrounded:not_in_evidence"]


def test_line_item_survives_on_description_or_amount_alone() -> None:
    out, _ = ground_line_item(item("Gadget", 9, 9.0, 300.0), ROW)
    assert out == item(None, None, None, 300.0)
    out2, _ = ground_line_item(item("Widget blue", 9, 9.0, 999.0), ROW)
    assert out2 == item("Widget blue", None, None, None)


def test_line_item_without_description_or_amount_is_dropped() -> None:
    out, notes = ground_line_item(item("Gadget", 2, 150.0, 999.0), ROW)
    assert out is None and "item_dropped" in notes
    out2, notes2 = ground_line_item(item("Widget", 2, 150.0, 300.0), {})
    assert out2 is None and "description:ungrounded:unknown_line" in notes2


# ---------------------------------------------------------------- normal forms


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Müller GmbH", "müller"),
        ("Société Générale S.A.", "société générale"),
        ("Acme Widgets B.V.", "acme widgets"),
        ("Foo Pty Ltd", "foo"),
        ("Co", "co"),  # never normalized to empty
        ("Corporation Holdings Inc", "corporation holdings"),
        ("Acme.Inc", "acme"),  # a dot between words separates them
        ("J.P. Morgan S.A.", "jp morgan"),
    ],
)
def test_supplier_normal_forms(name: str, expected: str) -> None:
    assert normalize_supplier(name) == expected


# ---------------------------------------------------------------- performance


def test_thousand_line_document_is_fast() -> None:
    lines = {
        f"p1l{n}": line(
            f"Item {n} description text   {n % 9 + 1}   {n}.50   {n * 3}.75", lid=f"p1l{n}"
        )
        for n in range(1, 1001)
    }
    t0 = time.perf_counter()
    for n in range(1, 1001):
        it = LineItem(
            evidence=[f"p1l{n}"],
            description=f"Item {n} description text",
            quantity=n % 9 + 1,
            unit_price=n + 0.5,
            amount=n * 3 + 0.75,
        )
        out, notes = ground_line_item(it, lines)
        assert out == it and notes == []
    for n in range(1, 1001):
        assert ground_field("total", num(n * 3 + 0.75, f"p1l{n}"), lines, "ocr").status == "exact"
    assert time.perf_counter() - t0 < 1.0


# ---------------------------------------------------------------- ACC1: document-level settling


def _lines(*texts: str) -> dict[str, Line]:
    return {f"p1l{k}": line(t, lid=f"p1l{k}") for k, t in enumerate(texts, 1)}


def test_code_line_finds_the_iso_code_printed_elsewhere() -> None:
    from docintel.pipeline.ground import code_line

    lines = _lines("Total $16,385.37", "Payment due within 30 days.", "All amounts in USD.")
    assert code_line("USD", lines) == "p1l3"
    assert code_line("EUR", lines) is None
    assert code_line("TRY", _lines("Try our new plan")) is None  # a word, not a code


def _settle(texts: tuple[str, ...], value: str) -> tuple[Grounded, Grounded]:
    from docintel.pipeline.ground import settle_date

    lines = _lines(*texts)
    g = ground_field("invoice_date", dt(value, "p1l1"), lines, "text_layer")
    assert "ambiguous_date" in g.notes
    return g, settle_date(g, lines)


def test_cues_confirm_the_read_order() -> None:
    """B1 (diag 0003, read month-first): the labelled due date and the 30-day term back
    month-first, so the value is confirmed and no longer ambiguous."""
    g, got = _settle(
        ("Invoice Date: 03/11/2025", "Due Date: 04/10/2025", "Payable within 30 days"),
        "2025-03-11",
    )
    assert got.value == date(2025, 3, 11) and got.evidence == g.evidence
    assert "ambiguous_date" not in got.notes and "date_order_mdy" in got.notes


def test_cues_never_flip_the_value() -> None:
    """Fix round 1: the model read 03/11/2025 day-first; the cues back month-first. The value
    stays (a second reader that agrees with the model must not be overruled), still ambiguous,
    with the cue noted for document._Doc.resolve_date."""
    _, got = _settle(
        ("Invoice Date: 03/11/2025", "Due Date: 04/10/2025", "Payable within 30 days"),
        "2025-11-03",
    )
    assert got.value == date(2025, 11, 3)
    assert "ambiguous_date" in got.notes and "date_cue_mdy" in got.notes


def test_a_labelled_date_with_a_part_over_twelve_confirms() -> None:
    _, got = _settle(("Date: 03/04/2026", "Delivery date: 25/04/2026"), "2026-04-03")
    assert "date_order_dmy" in got.notes and got.value == date(2026, 4, 3)


def test_term_decides_when_both_readings_run_forward() -> None:
    """diag 0024: 09/01/2026, due 10/01/2026: forward both ways; Net 30 fits month-first."""
    _, got = _settle(("Invoice date 09/01/2026", "Due 10/01/2026", "Net 30"), "2026-09-01")
    assert "date_order_mdy" in got.notes


@pytest.mark.parametrize(
    "texts,value",
    [
        # fix round 1 review probes: none of these may settle a correctly read date the other way
        (("Rechnungsdatum: 03/04/2026", "Tel: 089 12-34-56"), "2026-04-03"),  # phone number
        (("Invoice date: 03/04/2026", "Item SKU 05-14-22   2   10.00"), "2026-04-03"),  # SKU
        (  # an order date printed after the invoice date; only the due date is compared
            ("Invoice date: 01/05/2026", "Order date: 02/04/2026", "Due date: 03/06/2026"),
            "2026-05-01",
        ),
        (  # a 30-day returns window and a ship date are no payment term with a due date
            ("Invoice date: 04/05/2026", "Ship date 03/06/2026", "Returns within 30 days"),
            "2026-05-04",
        ),
        (("Date: 03/04/2026",), "2026-04-03"),  # nothing else on the page
        (("Date: 03/04/2026", "Shipped 2026-05-02", "Due 2. Mai 2026"), "2026-04-03"),  # ISO
        (("Date: 03/04/2026", "Due: 25/04/2026", "Delivered: 04/13/2026"), "2026-04-03"),  # clash
        # a due label on the line above belongs to that line, not to a date below it
        (
            ("Invoice date: 03/04/2026", "Amount due: $1,250.00", "Delivery date: 02/06/2026"),
            "2026-04-03",
        ),
        (("Invoice date: 03/04/2026", "Amount due: $1,250.00", "02/06/2026"), "2026-04-03"),
        # "Netto 1.190,00" is an amount, not a 1-day term
        (("Invoice date 09/01/2026", "Due 10/01/2026", "Netto 1.190,00"), "2026-01-09"),
        (("Invoice date 09/01/2026", "Due 10/01/2026", "Net 1,234.56"), "2026-01-09"),
    ],
)
def test_no_usable_cue_leaves_the_date_ambiguous(texts: tuple[str, ...], value: str) -> None:
    g, got = _settle(texts, value)
    assert got == g and got.value == date.fromisoformat(value)


def test_dotted_and_unambiguous_dates_are_left_alone() -> None:
    from docintel.pipeline.ground import settle_date

    lines = _lines("Datum: 03.04.2026", "Fällig: 03/05/2026")
    g = ground_field("invoice_date", dt("2026-04-03", "p1l1"), lines, "text_layer")
    assert g.notes == [] and settle_date(g, lines) == g
