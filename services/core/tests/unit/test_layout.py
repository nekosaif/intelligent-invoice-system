from docintel.pipeline.layout import group_lines
from docintel.types import Span


def test_spans_on_one_row_become_one_line() -> None:
    spans = [
        Span(text="Widget A", bbox=(50, 100, 250, 130), conf=0.99),
        Span(text="2", bbox=(600, 102, 620, 131), conf=0.98),
        Span(text="10.00", bbox=(800, 101, 900, 130), conf=0.97),
        Span(text="Total", bbox=(50, 300, 150, 330), conf=0.99),
    ]
    lines = group_lines(spans, page_no=3)
    assert [line.id for line in lines] == ["p3l1", "p3l2"]
    first = lines[0]
    assert first.text.split() == ["Widget", "A", "2", "10.00"]
    assert first.text.index("2") - first.text.index("A") > 10
    assert first.bbox == (50, 100, 900, 131)


def test_lines_are_top_to_bottom_and_spans_left_to_right() -> None:
    spans = [
        Span(text="b", bbox=(300, 200, 320, 220), conf=1.0),
        Span(text="top", bbox=(10, 10, 60, 30), conf=1.0),
        Span(text="a", bbox=(10, 205, 30, 223), conf=1.0),
        Span(text="  ", bbox=(500, 500, 510, 510), conf=1.0),  # blank: dropped
    ]
    lines = group_lines(spans, page_no=1)
    assert [(line.id, line.text.split()) for line in lines] == [
        ("p1l1", ["top"]),
        ("p1l2", ["a", "b"]),
    ]
    assert [s.text for s in lines[1].spans] == ["a", "b"]


def test_half_height_overlap_is_the_threshold() -> None:
    # 20 px tall spans: 12 px overlap joins, 8 px overlap splits; touching spans get one space
    joined = group_lines(
        [Span(text="x", bbox=(0, 0, 10, 20), conf=1), Span(text="y", bbox=(10, 8, 20, 28), conf=1)],
        page_no=1,
    )
    split = group_lines(
        [
            Span(text="x", bbox=(0, 0, 10, 20), conf=1),
            Span(text="y", bbox=(30, 12, 40, 32), conf=1),
        ],
        page_no=1,
    )
    assert [line.text for line in joined] == ["x y"]
    assert [line.text for line in split] == ["x", "y"]


def test_a_tall_margin_span_does_not_swallow_the_page() -> None:
    spans = [
        Span(text="VERTICAL LEGAL TEXT", bbox=(10, 90, 40, 400), conf=1.0),
        Span(text="Invoice 1", bbox=(100, 100, 300, 130), conf=1.0),
        Span(text="Date", bbox=(100, 200, 200, 230), conf=1.0),
        Span(text="Total 9", bbox=(100, 300, 250, 330), conf=1.0),
    ]
    assert [line.text for line in group_lines(spans, page_no=1)] == [
        "VERTICAL LEGAL TEXT",
        "Invoice 1",
        "Date",
        "Total 9",
    ]


def test_a_row_does_not_grow_past_its_first_span() -> None:
    # Each span overlaps the previous one by more than half, but not the first: a chain of
    # slightly lower spans must not merge rows 100 px apart.
    spans = [
        Span(text=f"s{i}", bbox=(i * 100, 100 + i * 12, i * 100 + 50, 130 + i * 12), conf=1)
        for i in range(5)
    ]
    assert len(group_lines(spans, page_no=1)) > 1


def test_a_zero_height_span_joins_its_row() -> None:
    spans = [
        Span(text="Total", bbox=(0, 100, 50, 130), conf=1.0),
        Span(text="9", bbox=(80, 110, 90, 110), conf=1.0),
    ]
    assert [line.text.split() for line in group_lines(spans, page_no=1)] == [["Total", "9"]]


def test_a_label_does_not_join_a_taller_block_in_the_next_column() -> None:
    """B5 (diag 0003, t04): "Invoice #" (y 350-381) and the address block of the next column
    (y 363-406) overlap by 0.58 of the label but 0.42 of the block: two lines, so the postcode
    no longer reads as the invoice number."""
    spans = [
        Span(text="Invoice #", bbox=(150, 350, 400, 381), conf=1),
        Span(text="86679 Justinhaven", bbox=(1500, 363, 1900, 406), conf=1),
        Span(text="B-2025-0004", bbox=(150, 400, 450, 431), conf=1),
    ]
    assert [line.text.split() for line in group_lines(spans, page_no=1)] == [
        ["Invoice", "#"],
        ["86679", "Justinhaven"],
        ["B-2025-0004"],
    ]


def test_a_label_keeps_its_value_printed_a_little_lower() -> None:
    """diag 0022: "Sub-total" and its amount sit 2-6 px below a left label of the same row; the
    amount still joins (its nearest span is the label beside it, 30 of 36 px shared)."""
    spans = [
        Span(text="Bill No", bbox=(233, 430, 327, 457), conf=1),
        Span(text="Issued", bbox=(929, 430, 1020, 457), conf=1),
        Span(text="Sub-total", bbox=(1642, 437, 1807, 469), conf=1),
        Span(text="13,951.52", bbox=(2045, 439, 2224, 475), conf=1),
    ]
    assert [line.text.split() for line in group_lines(spans, page_no=1)] == [
        ["Bill", "No", "Issued", "Sub-total", "13,951.52"]
    ]


def test_item_rows_with_a_small_symbol_stay_one_line() -> None:
    spans = [
        Span(text="Router 55", bbox=(100, 500, 400, 540), conf=1),
        Span(text="10", bbox=(900, 503, 950, 539), conf=1),
        Span(text="€", bbox=(1300, 515, 1315, 532), conf=1),  # small glyph inside the row
        Span(text="6,142.40", bbox=(1320, 501, 1500, 541), conf=1),
    ]
    assert len(group_lines(spans, page_no=1)) == 1


def test_a_larger_amount_on_a_labels_baseline_joins_it() -> None:
    """Fix round 1 (review probe): a scan's label and a larger bold amount sharing a baseline
    overlap by exactly half of the taller span; one line, label first."""
    for label, amount in (
        (Span(text="Amount payable", bbox=(100, 100, 400, 125), conf=1),
         Span(text="1,234.00", bbox=(1200, 80, 1500, 120), conf=1)),
        (Span(text="Total", bbox=(100, 100, 200, 120), conf=1),
         Span(text="1,234.00", bbox=(1200, 82, 1500, 121), conf=1)),
    ):  # fmt: skip
        [line] = group_lines([label, amount], page_no=1)
        assert line.text.split()[-1] == "1,234.00" and line.text.startswith(label.text)
