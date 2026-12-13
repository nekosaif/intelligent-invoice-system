import asyncio
from decimal import Decimal
from typing import Any

import pytest

from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMRefused
from docintel.ai.schema import SheetColumns, SheetMapping
from docintel.pipeline.sheets import (
    col_letter,
    map_sheet,
    rows_to_invoices,
    sheet_as_pages,
    validate_mapping,
)
from tests.fakes import FakeLLM


def mapping(kind: str = "register", header_row: int | None = 0, **cols: int) -> SheetMapping:
    full: dict[str, int | None] = dict.fromkeys(SheetColumns.model_fields)
    full.update(cols)
    return SheetMapping(kind=kind, header_row=header_row, columns=SheetColumns(**full))


LINE_MAPPING = mapping(
    "line_items", header_row=-1, invoice_number=0, description=1, quantity=2, unit_price=3, amount=4
)


def test_register_rows_become_invoices() -> None:
    rows: list[list[Any]] = [
        ["Invoice", "Supplier", "Date", "Total"],
        ["INV-1", "Acme", "2026-03-04", 100.0],
        ["INV-2", "Bolt", "2026-03-05", 250.5],
        ["INV-3", "Acme", "2026-03-06", "1.234,56"],
    ]
    m = mapping(invoice_number=0, supplier_name=1, invoice_date=2, total=3)
    out = rows_to_invoices(rows[1:], m, "Reg")
    assert [(i.invoice_number, i.total) for i in out] == [
        ("INV-1", Decimal("100")),
        ("INV-2", Decimal("250.5")),
        ("INV-3", Decimal("1234.56")),
    ]
    assert out[0].evidence["total"] == "Reg!D2"
    assert out[0].invoice_date == "2026-03-04"
    assert out[0].number_norm == "INV1"


def test_title_rows_and_totals_row() -> None:
    rows: list[list[Any]] = [["ACME LTD"], ["Invoice register Q1"], [], ["Invoice", "Total"],
            ["INV-1", 10.0], ["INV-2", 20.0], ["Total", 30.0], [None, None]]  # fmt: skip
    m = mapping(header_row=3, invoice_number=0, total=1)
    out = rows_to_invoices(rows[4:], m, "S")
    assert [i.invoice_number for i in out] == ["INV-1", "INV-2"]
    assert out[1].evidence["total"] == "S!B6"  # 1-based, offset by header_row


def test_totals_variants_and_all_empty_rows_skipped() -> None:
    m = mapping(invoice_number=0, total=1)
    rows: list[list[Any]] = [
        ["INV-1", 1],
        ["Grand Total", 9],
        [None, 9, "Sum"],
        ["", None],
        ["  ", ""],
        ["subtotal:", 3],
    ]
    out = rows_to_invoices(rows, m, "S")
    assert [i.invoice_number for i in out] == ["INV-1"]


def test_line_item_sheet_groups_by_invoice() -> None:
    rows: list[list[Any]] = [
        ["INV-1", "Widget", 2, 5.0, 10.0],
        ["INV-2", "Bolt", 1, 3.0, 3.0],
        ["INV-1", "Gadget", 1, 7.0, 7.0],
    ]
    out = rows_to_invoices(rows, LINE_MAPPING, "L")
    assert [(i.invoice_number, len(i.line_items)) for i in out] == [("INV-1", 2), ("INV-2", 1)]
    li = out[0].line_items[1]
    assert (li.description, li.quantity, li.unit_price, li.amount) == (
        "Gadget",
        Decimal(1),
        Decimal("7.0"),
        Decimal("7.0"),
    )
    assert li.evidence["amount"] == "L!E3"  # header_row -1 -> first data row is row 1


def test_line_items_group_by_normalised_number() -> None:
    rows: list[list[Any]] = [["INV-1", "a", 1, 1, 1], ["inv 1", "b", 1, 1, 1]]
    assert len(rows_to_invoices(rows, LINE_MAPPING, "L")) == 1


def test_money_is_decimal_from_str_not_float() -> None:
    out = rows_to_invoices([["A", 0.1, 3]], mapping(invoice_number=0, subtotal=1, total=2), "S")
    assert out[0].subtotal == Decimal("0.1") and out[0].total == Decimal(3)
    assert isinstance(out[0].total, Decimal)


def test_bad_amount_text_is_null_with_note() -> None:
    out = rows_to_invoices(
        [["A", "see note", "10 20"]], mapping(invoice_number=0, tax=1, total=2), "S"
    )
    assert out[0].tax is None and "unparseable_tax" in out[0].notes
    assert out[0].total is None and "unparseable_total" in out[0].notes


def test_ambiguous_date_keeps_day_first_and_notes() -> None:
    out = rows_to_invoices([["A", "03/04/2026"], ["B", "2026-03-05T00:00:00"]],
                           mapping(invoice_number=0, invoice_date=1), "S")  # fmt: skip
    assert out[0].invoice_date == "2026-04-03" and "ambiguous_date" in out[0].notes
    assert out[1].invoice_date == "2026-03-05" and not out[1].notes


def test_currency_normalised() -> None:
    out = rows_to_invoices([["A", "€"], ["B", "usd"]], mapping(invoice_number=0, currency=1), "S")
    assert [i.currency for i in out] == ["EUR", "USD"]


def test_column_letters_past_z() -> None:
    assert [col_letter(i) for i in (0, 25, 26, 27, 51, 52, 701, 702)] == [
        "A",
        "Z",
        "AA",
        "AB",
        "AZ",
        "BA",
        "ZZ",
        "AAA",
    ]
    row: list[Any] = [None] * 27 + [12]
    out = rows_to_invoices([row], mapping(header_row=0, total=27), "S")
    assert out[0].evidence["total"] == "S!AB2"


def test_sheet_name_with_space_is_quoted() -> None:
    out = rows_to_invoices([["A"]], mapping(invoice_number=0), "Q1 it's")
    assert out[0].evidence["invoice_number"] == "'Q1 it''s'!A2"


def test_rows_are_streamed() -> None:
    def gen() -> Any:
        for i in range(100_000):
            yield [f"INV-{i}", 1]
        raise AssertionError("not reached")  # pragma: no cover

    it = iter(gen())
    seen = 0

    def limited() -> Any:
        nonlocal seen
        for row in it:
            seen += 1
            yield row
            if seen == 1000:
                return

    assert len(rows_to_invoices(limited(), mapping(invoice_number=0, total=1), "S")) == 1000


def test_other_and_single_invoice_yield_nothing() -> None:
    assert rows_to_invoices([["A", 1]], mapping("other"), "S") == []
    assert rows_to_invoices([["A", 1]], mapping("single_invoice", None), "S") == []


# ---------------------------------------------------------------- validate_mapping


def test_mapping_to_a_missing_column_is_dropped() -> None:
    m = validate_mapping(mapping(total=9, invoice_number=0), [["Invoice", "Total"]])
    assert m.columns.total is None and m.columns.invoice_number == 0


def test_mapping_to_empty_header_cell_or_negative_is_dropped() -> None:
    m = validate_mapping(mapping(total=1, tax=-1, invoice_number=0), [["Invoice", " ", "x"]])
    assert (m.columns.total, m.columns.tax, m.columns.invoice_number) == (None, None, 0)


def test_no_usable_header_row_drops_all() -> None:
    assert validate_mapping(mapping(header_row=None, total=0), [["Total"]]).columns.total is None
    assert validate_mapping(mapping(header_row=5, total=0), [["Total"]]).columns.total is None


def test_shared_column_same_kind_dropped_different_kind_kept() -> None:
    p = [["Amount", "Name"]]
    m = validate_mapping(mapping(total=0, amount=0, supplier_name=1, customer_name=1), p)
    assert (m.columns.total, m.columns.amount) == (None, None)
    assert (m.columns.supplier_name, m.columns.customer_name) == (None, None)
    m = validate_mapping(mapping(total=0, currency=0, invoice_number=1), p)
    assert (m.columns.total, m.columns.currency, m.columns.invoice_number) == (0, 0, 1)


# ---------------------------------------------------------------- map_sheet


def _fake(item: Any) -> FakeLLM:
    return FakeLLM({"map": item})


def test_huge_sheet_costs_one_call() -> None:
    llm = _fake(mapping(invoice_number=0, total=1))
    preview = [["Invoice", "Total"]] + [[f"INV-{i}", 1.0] for i in range(19)]
    got = asyncio.run(map_sheet(preview, llm))
    assert len(llm.calls) == 1 and llm.calls[0]["stage"] == "map" and got.columns.total == 1


def test_preview_format_skips_empty_rows_keeps_index_and_caps_at_20() -> None:
    llm = _fake(mapping())
    preview: list[list[Any]] = [["T"], [], ["Inv\nNo", None, "x"], *([["r", 1]] * 30)]
    asyncio.run(map_sheet(preview, llm))
    text = str(llm.calls[0]["text"])
    lines = text.splitlines()[1:-1]
    assert lines[0] == "[r0] c0: T"
    assert lines[1] == "[r2] c0: Inv No | c1: | c2: x"
    assert len(lines) == 20 and text.startswith("<document>")


@pytest.mark.parametrize(
    "exc", [LLMRefused(), LLMInvalidOutput(), LLMContextOverflow(estimate=2, limit=1)]
)
def test_llm_failure_gives_other_mapping(exc: Exception) -> None:
    got = asyncio.run(map_sheet([["Invoice"]], _fake(exc)))
    assert got.kind == "other" and got.header_row is None
    assert set(got.columns.model_dump().values()) == {None}


# ---------------------------------------------------------------- sheet_as_pages


def test_sheet_as_pages_one_line_per_row() -> None:
    (page,) = sheet_as_pages([["Invoice", "INV-9"], [], [None, "Total", 12.5]], 2)
    assert page.source == "sheet" and page.page_no == 2
    assert [(ln.id, ln.text) for ln in page.lines] == [
        ("p2l1", "Invoice   INV-9"),
        ("p2l3", "Total   12.5"),
    ]
    assert page.lines[1].spans[0].bbox == (1.0, 2.0, 2.0, 3.0)


def test_blank_number_continues_previous_invoice() -> None:
    rows: list[list[Any]] = [
        ["INV-1", "a", 1, 1, 1],
        [None, "b", 1, 1, 1],
        ["INV-2", "c", 1, 1, 1],
        ["", "d", 1, 1, 1],
    ]
    out = rows_to_invoices(rows, LINE_MAPPING, "L")
    assert [(i.invoice_number, len(i.line_items)) for i in out] == [("INV-1", 2), ("INV-2", 2)]
    assert [ln.notes for ln in out[0].line_items] == [[], ["inherited_invoice_number"]]
    assert out[1].line_items[1].notes == ["inherited_invoice_number"]


def test_leading_blank_numbers_stay_numberless() -> None:
    rows: list[list[Any]] = [[None, "x", 1, 1, 1], [None, "y", 1, 1, 1], ["INV-1", "a", 1, 1, 1]]
    out = rows_to_invoices(rows, LINE_MAPPING, "L")
    assert [(i.invoice_number, len(i.line_items)) for i in out] == [(None, 2), ("INV-1", 1)]
    assert "no_invoice_number" in out[0].notes
    assert out[0].line_items[1].notes == []


def test_no_number_column_stays_numberless() -> None:
    m = mapping("line_items", header_row=0, description=0, amount=1)
    out = rows_to_invoices([["a", 1], ["b", 2]], m, "L")
    assert len(out) == 1 and out[0].invoice_number is None and len(out[0].line_items) == 2


def test_register_blank_number_is_not_inherited() -> None:
    m = mapping(invoice_number=0, total=1)
    out = rows_to_invoices([["INV-1", 1], [None, 2], ["INV-2", 3]], m, "S")
    assert [(i.invoice_number, i.total) for i in out] == [
        ("INV-1", Decimal(1)), (None, Decimal(2)), ("INV-2", Decimal(3))]  # fmt: skip


def test_sheet_dot_with_three_decimals_is_a_decimal_point() -> None:
    """I7: CSV cells are strings; a sheet writes 12.5 as "12.500", never as 12 thousand. A
    column whose other cells print "1.234,56" proves the dot groups thousands there."""
    from docintel.pipeline.sheets import dot_grouped_columns

    rows: list[list[Any]] = [
        ["INV-1", "Desk", "2.000", "1.500", "12.500"],
        ["INV-1", "Pen", "1", "250.000", "250.000"],
    ]
    out = rows_to_invoices(rows, LINE_MAPPING, "L", dot_grouped_columns(rows))
    got = [(x.quantity, x.unit_price, x.amount) for x in out[0].line_items]
    assert got == [
        (Decimal("2.000"), Decimal("1.500"), Decimal("12.500")),
        (Decimal(1), Decimal("250.000"), Decimal("250.000")),
    ]
    german: list[list[Any]] = [
        ["INV-2", "x", "1", "1.234,56", "12.500"],
        ["INV-2", "y", "1", "", "1.000.000"],
    ]
    dots = dot_grouped_columns(german)
    assert dots == {3, 4}
    amounts = [x.amount for x in rows_to_invoices(german, LINE_MAPPING, "L", dots)[0].line_items]
    assert amounts == [Decimal(12500), Decimal(1000000)]
