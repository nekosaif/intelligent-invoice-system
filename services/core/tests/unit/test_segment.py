import asyncio
import time

import pytest

from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMRefused
from docintel.ai.schema import PairVerdict
from docintel.pipeline.segment import (
    Segment,
    find_invoice_number,
    find_page_x_of_y,
    rule_verdict,
    segment,
)
from docintel.types import Line, PageText
from tests.fakes import FakeLLM


def pg(n: int, text: str) -> PageText:
    lines = [
        Line(id=f"p{n}l{i}", text=t, bbox=(0.0, 0.0, 1.0, 1.0), spans=[])
        for i, t in enumerate(text.split("\n"), 1)
        if text
    ]
    return PageText(page_no=n, width=100, height=100, source="ocr", lines=lines)


SAME = PairVerdict(same_document=True, reason="rows continue")
NEW = PairVerdict(same_document=False, reason="new header")


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM({"segment": SAME})


def seg(pages: list[PageText], llm: FakeLLM, **kw: int) -> list[Segment]:
    return asyncio.run(segment(pages, llm, **kw))


def ranges(segs: list[Segment]) -> list[tuple[int, int]]:
    return [(s.page_from, s.page_to) for s in segs]


def test_page_counters_split_without_llm(fake_llm: FakeLLM) -> None:
    pages = [pg(1, "Page 1 of 2"), pg(2, "Page 2 of 2"), pg(3, "Page 1 of 1")]
    assert ranges(seg(pages, fake_llm)) == [(1, 2), (3, 3)] and not fake_llm.calls


def test_invoice_number_change_splits(fake_llm: FakeLLM) -> None:
    pages = [pg(1, "Invoice No: INV-1"), pg(2, "Invoice No: INV-2")]
    assert len(seg(pages, fake_llm)) == 2 and not fake_llm.calls


def test_headerless_continuation_stays_attached(fake_llm: FakeLLM) -> None:
    pages = [
        pg(1, "Invoice No: INV-1\nWidget 10.00"),
        pg(2, "Gadget 5.00\nTotal 15.00"),
        pg(3, "Invoice No: INV-2"),
    ]
    fake_llm.responses["segment"] = [SAME, NEW]
    assert ranges(seg(pages, fake_llm)) == [(1, 2), (3, 3)]
    assert len(fake_llm.calls) == 2


def test_single_page(fake_llm: FakeLLM) -> None:
    assert ranges(seg([pg(1, "x")], fake_llm)) == [(1, 1)]


def test_empty(fake_llm: FakeLLM) -> None:
    assert seg([], fake_llm) == []


def test_thousand_pages_of_rules_is_fast(fake_llm: FakeLLM) -> None:
    pages = [
        pg(i, f"Invoice No: INV-{(i + 1) // 2}\nPage {2 - i % 2} of 2") for i in range(1, 1001)
    ]
    t = time.perf_counter()
    segs = seg(pages, fake_llm)
    assert len(segs) == 500 and not fake_llm.calls and time.perf_counter() - t < 2


def test_llm_calls_are_bounded() -> None:
    llm = FakeLLM({"segment": SAME}, delay=0.01)
    pages = [pg(i, f"row {i}") for i in range(1, 21)]
    segs = seg(pages, llm, concurrency=3)
    assert ranges(segs) == [(1, 20)] and len(llm.calls) == 19 and llm.peak == 3


def test_default_concurrency_from_settings() -> None:
    llm = FakeLLM({"segment": SAME}, delay=0.01)
    seg([pg(i, f"row {i}") for i in range(1, 10)], llm)
    assert llm.peak == 2


@pytest.mark.parametrize(
    "err", [LLMRefused(), LLMInvalidOutput(), LLMContextOverflow(estimate=2, limit=1)]
)
def test_llm_failure_joins_and_flags_uncertain(err: Exception) -> None:
    llm = FakeLLM({"segment": err})
    segs = seg([pg(1, "a"), pg(2, "b")], llm)
    assert ranges(segs) == [(1, 2)]
    b = segs[0].boundaries[0]
    assert (b.method, b.split, b.confidence) == ("llm", False, 0.5) and b.note
    assert segs[0].uncertain_split


def test_failure_flags_both_neighbours() -> None:
    pages = [pg(1, "Page 1 of 1"), pg(2, "x"), pg(3, "Page 1 of 1")]
    llm = FakeLLM({"segment": [NEW]})
    segs = seg(pages, llm)
    assert ranges(segs) == [(1, 1), (2, 2), (3, 3)]
    assert [s.uncertain_split for s in segs] == [True, True, False]  # llm 0.75 < 0.8


def test_confident_rules_not_uncertain(fake_llm: FakeLLM) -> None:
    segs = seg([pg(1, "Page 1 of 1"), pg(2, "Page 1 of 1")], fake_llm)
    assert not any(s.uncertain_split for s in segs)


def test_blank_separator_splits_and_is_skipped(fake_llm: FakeLLM) -> None:
    pages = [pg(1, "a"), pg(2, "b"), pg(3, ""), pg(4, "  "), pg(5, "c")]
    fake_llm.responses["segment"] = SAME
    segs = seg(pages, fake_llm)
    assert ranges(segs) == [(1, 2), (5, 5)]
    assert segs[0].skipped_pages == [3, 4] and segs[1].skipped_pages == []
    assert len(fake_llm.calls) == 1  # only the 1-2 pair; blanks never reach the LLM
    assert segs[0].boundaries[-1].method == "blank_page"


def test_leading_and_all_blank(fake_llm: FakeLLM) -> None:
    segs = seg([pg(1, ""), pg(2, "a")], fake_llm)
    assert ranges(segs) == [(2, 2)] and segs[0].skipped_pages == [1]
    assert seg([pg(1, ""), pg(2, "")], fake_llm) == []


def test_find_page_x_of_y() -> None:
    assert find_page_x_of_y(pg(1, "foo\nPage 2 of 7")) == (2, 7)
    assert find_page_x_of_y(pg(1, "PAGE 3/4")) == (3, 4)
    assert find_page_x_of_y(pg(1, "Page 9 of 3")) is None
    assert find_page_x_of_y(pg(1, "nothing")) is None


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Invoice No: INV-1", "INV-1"),
        ("Invoice #  1234", "1234"),
        ("INVOICE NUMBER: A/22/9.", "A/22/9"),
        ("Inv No. 55", "55"),
        ("Bill No 77", "77"),
        ("Facture N° F-9", "F-9"),
        ("Rechnung Nr. 2026-5", "2026-5"),
        ("Invoice No:\nINV-9\nDate 01/02/2026", "INV-9"),
        ("Invoice Number\n\nX77", "X77"),
        ("Invoice No: 12/05/2026", None),
        ("Invoice No: 2026-05-12", None),
        ("Invoice Date: 2026-05-12", None),
        ("Invoice Total: 100.00", None),
        ("Invoice No: Page 1 of 2", None),
        ("Invoice No:\n12 May 2026", None),
        ("Invoice No:\n12 Mai 2026", None),
        ("Invoice No: 1 of 2", None),
        ("Invoice No: 3/4", None),
        ("Invoice No:\n100.00", None),
        ("Invoice No: 7", None),
        ("Invoice No:\nINV-2026-0042", "INV-2026-0042"),
        ("Invoice #: 12345", "12345"),
        ("Credit Note No: CN-7", "CN-7"),
        ("Debit Note #: D1", "D1"),
        ("CN No 55", "55"),
        ("Invoice\nNo", None),
    ],
)
def test_find_invoice_number(text: str, want: str | None) -> None:
    assert find_invoice_number(pg(1, text)) == want


def test_rule_verdict_number_normal_form() -> None:
    b = rule_verdict(pg(1, "Invoice No: inv-001"), pg(2, "Invoice #: INV001"))
    assert b is not None and not b.split and b.method == "invoice_number" and b.confidence == 0.95
    assert b.after_page == 1


def test_rule_verdict_counters_join_and_unclear() -> None:
    b = rule_verdict(pg(1, "Page 1 of 3"), pg(2, "Page 2 of 3"))
    assert b is not None and not b.split and b.method == "page_x_of_y" and b.confidence == 0.98
    assert rule_verdict(pg(1, "Invoice No: A1"), pg(2, "Gadget 5.00")) is None


def test_statement_page_with_many_numbers_is_not_ruled(fake_llm: FakeLLM) -> None:
    a = pg(1, "Invoice No: INV-1\nInvoice No: INV-2")
    b = pg(2, "Invoice No: INV-9\nInvoice No: INV-10")
    assert rule_verdict(a, b) is None
    segs = seg([a, b], fake_llm)
    assert len(fake_llm.calls) == 1 and ranges(segs) == [(1, 2)] and segs[0].uncertain_split


def test_one_number_each_but_other_has_two_is_unclear() -> None:
    assert rule_verdict(pg(1, "Invoice No: A1"), pg(2, "Invoice No: A1\nInvoice No: A2")) is None


def test_credit_note_label_splits_by_rule(fake_llm: FakeLLM) -> None:
    segs = seg([pg(1, "Invoice No: INV-1"), pg(2, "Credit Note No: CN-7")], fake_llm)
    assert len(segs) == 2 and not fake_llm.calls
    assert segs[0].boundaries[0].confidence == 0.95


def test_blank_inside_counted_document_joins(fake_llm: FakeLLM) -> None:
    segs = seg([pg(1, "Page 1 of 3"), pg(2, ""), pg(3, "Page 3 of 3")], fake_llm)
    assert ranges(segs) == [(1, 3)] and segs[0].skipped_pages == [2]
    assert not segs[0].uncertain_split and not fake_llm.calls


def test_blank_without_counters_splits_uncertain(fake_llm: FakeLLM) -> None:
    segs = seg([pg(1, "Page 1 of 3"), pg(2, ""), pg(3, "Page 1 of 3")], fake_llm)
    assert ranges(segs) == [(1, 1), (3, 3)]
    assert segs[0].boundaries[-1].confidence < 0.8 and all(s.uncertain_split for s in segs)


TABLE = "Description   Qty   Unit Price   Amount"
PAGE_1 = (
    f"Acme Ltd\n12 High Street\nInvoice No: INV-7\nBill to: Globex\n{TABLE}\n"
    "Router 55   10   614.24   6,142.40\nCable set 12   2   10.00   20.00"
)  # its table runs to the bottom of the page


def test_repeated_table_header_backs_a_join_with_full_confidence() -> None:
    """B3: B opens with A's item-table header and more rows, and the LLM joins: certain, no
    uncertain_split. Without the cue the flag stays; the LLM's split verdict always stands."""
    a = pg(1, PAGE_1)
    b = pg(2, f"{TABLE}\nCopper pipe 543   1   648.40   648.40\nTotal   6,790.80")
    [one] = seg([a, b], FakeLLM({"segment": SAME}))
    assert not one.uncertain_split and one.boundaries[0].confidence >= 0.9
    assert one.boundaries[0].note and one.boundaries[0].note.startswith("repeated_table_header")
    bare = pg(2, "Copper pipe 543   1   648.40   648.40\nTotal   6,790.80")
    assert seg([a, bare], FakeLLM({"segment": SAME}))[0].uncertain_split  # no cue: real doubt
    # fix round 1: a cue never turns the LLM's split into a join
    assert len(seg([a, b], FakeLLM({"segment": NEW}))) == 2


def test_a_page_with_its_own_number_is_never_a_cued_continuation() -> None:
    from docintel.pipeline.segment import continuation_cue

    a = pg(1, PAGE_1)
    new = pg(2, f"{TABLE}\nInvoice No: INV-8\nDesk 1   2   10.00   20.00")
    late = pg(2, f"Acme Ltd\nBill to: Globex\nDate 2026-01-02\n{TABLE}\nDesk 1   2   10.00   20.00")
    assert continuation_cue(a, new) is None
    assert continuation_cue(a, late) is None  # a new invoice prints its header block first
    assert continuation_cue(a, pg(2, "Carried forward   6,142.40\nDesk 2   1   5.00")) == (
        "continued_marker"
    )


# fix round 1 review probe (/tmp/racc1/p2.py): two invoices from one supplier, same layout
ACME_1 = pg(
    1,
    "Acme Trading Ltd\n12 High Street, London EC1A 1BB\nInvoice: A-2041\nBill to: Globex\n"
    "Description   Qty   Amount\nWidget   2   20.00\nTotal   20.00\n"
    "Thank you for your continued business!",
)


@pytest.mark.parametrize("number", ["Invoice: A-2042", "Document A-2042"])
def test_two_invoices_of_one_supplier_get_no_cue(number: str) -> None:
    from docintel.pipeline.segment import continuation_cue

    b = pg(
        2,
        f"Acme Trading Ltd\n12 High Street, London EC1A 1BB\n{number}\nBill to: Initech\n"
        "Description   Qty   Amount\nGadget   1   99.00\nTotal   99.00",
    )
    assert continuation_cue(ACME_1, b) is None  # a letterhead above an address is no header
    # "Invoice: A-2042" splits by the number rule; "Document" reaches the LLM, whose split stands
    assert len(seg([ACME_1, b], FakeLLM({"segment": NEW}))) == 2


def test_continued_business_is_no_continuation_marker() -> None:
    from docintel.pipeline.segment import continuation_cue

    other = pg(2, "Initech GmbH\nRechnungs-Nr. 99\nKunde: Acme\nGadget   1   99.00")
    assert continuation_cue(ACME_1, other) is None
    plain = pg(2, "Gadget   1   99.00\nTotal   99.00")
    assert continuation_cue(ACME_1, plain) is None
    for marker in ("(continued)", "Continued on next page", "Fortsetzung", "(suite)"):
        assert continuation_cue(ACME_1, pg(2, f"{marker}\nGadget   1   99.00")) == (
            "continued_marker"
        )


@pytest.mark.parametrize(
    "label,number",
    [
        ("Invoice: A-2042", "A-2042"),
        ("Rechnungs-Nr. 4711", "4711"),
        ("Beleg-Nr. 4711", "4711"),
        ("N° de facture : F-12", "F-12"),
        ("Invoice 938 Caroline Junctions", None),  # a title beside an address: no label
    ],
)
def test_more_number_labels(label: str, number: str | None) -> None:
    assert find_invoice_number(pg(1, label)) == number


# C1 (Fable final review A): an invoice followed by its credit note that quotes the invoice
# number. The number rule joins them; the join stands (routing only), but the later page is
# named so the document goes to review. Text is pdftotext -layout of /tmp/ffa/probes/
# c_invoice_then_credit.pdf, Fable's reproduction.
LETTERHEAD = "Harbour Tools Ltd\nUnit 4, Quay Road, Bristol BS1 4AB · VAT GB 123 4567 89\n"
PROBE_INVOICE = pg(
    1,
    LETTERHEAD + "INVOICE\nInvoice No: INV-100\nInvoice date: 14 January 2026\n"
    "Bill to: Wren Joinery Ltd, 5 Mill Lane, Bath\nDESCRIPTION   QTY   UNIT PRICE   AMOUNT\n"
    "Cordless drill DX18   2   £50.00   £100.00\nSubtotal   £100.00\nVAT 20%   £20.00\n"
    "Total GBP   £120.00",
)
PROBE_CREDIT = pg(
    2,
    LETTERHEAD + "CREDIT NOTE CN-7\nRe: Invoice No: INV-100\nDate: 2 February 2026\n"
    "To: Wren Joinery Ltd, 5 Mill Lane, Bath\nDESCRIPTION   QTY   UNIT PRICE   AMOUNT\n"
    "Returned: Cordless drill DX18   1   £50.00   £50.00\nSubtotal   £50.00\nVAT 20%   £10.00\n"
    "Total credit GBP   £60.00",
)


def test_invoice_then_its_credit_note_is_joined_but_named(fake_llm: FakeLLM) -> None:
    from docintel.pipeline.segment import other_document_pages

    segs = seg([PROBE_INVOICE, PROBE_CREDIT], fake_llm)
    # the join decision is unchanged: one document, number rule, 0.95, not uncertain
    assert ranges(segs) == [(1, 2)] and not fake_llm.calls
    b = segs[0].boundaries[0]
    assert (b.method, b.split, b.confidence) == ("invoice_number", False, 0.95)
    assert not segs[0].uncertain_split
    assert other_document_pages([PROBE_INVOICE, PROBE_CREDIT]) == [2]


@pytest.mark.parametrize(
    "head",
    [
        "Zahlungserinnerung\nzu Rechnung Nr. INV-100",  # DE reminder
        "Mahnung\nRechnung Nr. INV-100",
        "Rappel de paiement\nFacture n° INV-100",  # FR reminder
        "Avoir AV-3\nFacture n° INV-100",  # FR credit note
        "Gutschrift G-9\nRechnungsnummer INV-100",
        "Statement of account\nInvoice No: INV-100",
        "Payment reminder for invoice no. INV-100",
        "Reference: Invoice No: INV-100",  # a reference to an invoice, no title
        "Credit memo CM-2\nInvoice No: INV-100",
        "Stornorechnung S-4\nRechnung Nr. INV-100",
        "Rechnungskorrektur K-1\nRechnung Nr. INV-100",
        "Facture d'avoir AV-3\nFacture n° INV-100",
    ],
)
def test_other_document_on_a_later_page_is_named(head: str) -> None:
    from docintel.pipeline.segment import other_document_pages

    later = pg(2, f"Harbour Tools Ltd\n{head}\nDate: 2 February 2026\nTotal   £60.00")
    assert other_document_pages([PROBE_INVOICE, later]) == [2]


@pytest.mark.parametrize(
    "page2",
    [
        # a genuine multi-page invoice: repeated header, "continued", table rows
        LETTERHEAD + "INVOICE (continued)\nInvoice No: INV-100\nPage 2 of 2\n"
        "Gadget   1   £10.00   £10.00\nTotal GBP   £130.00",
        "Gadget   1   £10.00   £10.00\nTotal GBP   £130.00\n"
        "Payment terms: 30 days. Credit notes are issued on request.\n"
        "Please quote the invoice number. A reminder is sent after 30 days.",  # body words, low
        # a continuation header that refers to its own invoice
        "Seite 2 zu Rechnung Nr. INV-100\nGadget   1   £10.00   £10.00",
        "Fortsetzung zur Rechnung Nr. INV-100\nGadget   1   £10.00   £10.00",
        "Continuation sheet for Invoice No: INV-100\nGadget   1   £10.00   £10.00",
    ],
)
def test_genuine_multi_page_invoice_is_not_named(page2: str) -> None:
    from docintel.pipeline.segment import other_document_pages

    assert other_document_pages([PROBE_INVOICE, pg(2, page2)]) == []


def test_multi_page_credit_note_is_not_named() -> None:
    from docintel.pipeline.segment import other_document_pages

    p2 = pg(2, LETTERHEAD + "CREDIT NOTE CN-7 (continued)\nRe: Invoice No: INV-100\nItem   £1.00")
    assert other_document_pages([PROBE_CREDIT.model_copy(update={"page_no": 1}), p2]) == []
    assert other_document_pages([PROBE_INVOICE]) == []  # one page: nothing was joined
