import asyncio
import re
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel

from docintel.ai.provider import (
    LLMContextOverflow,
    LLMInvalidOutput,
    LLMRefused,
    LLMResult,
    Stage,
)
from docintel.ai.schema import (
    DateField,
    HeaderFields,
    InvoiceExtraction,
    LineItem,
    NumField,
    StrField,
)
from docintel.config import Settings
from docintel.errors import PermanentError, TransientError
from docintel.pipeline.extract import ExtractOutcome, extract_document, send_images_mode
from docintel.types import Line, PageText
from tests.fakes import FakeLLM

ITEM_ROW = "Widget  2  9.99  19.98"
PNG = b"\x89PNG\r\n\x1a\n"


def page(n: int, source: str = "text_layer", rows: Sequence[str] = (ITEM_ROW,)) -> PageText:
    lines = [
        Line(id=f"p{n}l{i}", text=t, bbox=(0.0, 0.0, 1.0, 1.0), spans=[])
        for i, t in enumerate(rows, 1)
    ]
    return PageText(page_no=n, width=100, height=100, source=source, lines=lines)


def pages(k: int, **kw: Any) -> list[PageText]:
    return [page(n, **kw) for n in range(1, k + 1)]


def png(n: int) -> bytes:
    return PNG + bytes([n])


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings read the environment: an exported LLM_PROVIDER or EXTRACT_SEND_IMAGES must not
    change which images these tests expect (Task 13 minor, fixed in Task 27)."""
    for name in ("LLM_PROVIDER", "EXTRACT_SEND_IMAGES", "SECOND_READER"):
        monkeypatch.delenv(name, raising=False)


def cfg(**kw: Any) -> Settings:
    return Settings(**{"LLM_PROVIDER": "claude", "LLM_CONCURRENCY": 2, **kw})


def null_fields(**values: StrField | NumField | DateField) -> HeaderFields:
    empty: dict[str, Any] = {"raw_text": None, "evidence": [], "value": None}
    return HeaderFields.model_validate({**{n: empty for n in HeaderFields.model_fields}, **values})


def extraction(
    document_type: str = "invoice", total: float | None = None, line_items: Sequence[LineItem] = ()
) -> InvoiceExtraction:
    tot = NumField(raw_text=str(total), evidence=["p1l1"], value=total) if total else None
    return InvoiceExtraction(
        document_type=document_type,
        fields=null_fields(**({"total": tot} if tot else {})),
        line_items=list(line_items),
    )


def item(*evidence: str, desc: str | None = None) -> LineItem:
    return LineItem(
        evidence=list(evidence),
        description=desc or (evidence[0] if evidence else "none"),
        quantity=Decimal(1),
        unit_price=None,
        amount=Decimal("9.99"),
    )


def items(*ids: str) -> InvoiceExtraction:
    return extraction(line_items=[item(i) for i in ids])


HEADER = extraction(total=99.0)


def pages_in(text: str) -> list[int]:
    return sorted({int(p) for p in re.findall(r"\[p(\d+)l\d+\]", text)})


def pages_seen(llm: FakeLLM) -> list[list[int]]:
    return [pages_in(str(c["text"])) for c in llm.calls]


def images_seen(llm: FakeLLM) -> list[list[bytes]]:
    return [c["images"] for c in llm.calls]  # type: ignore[misc]


def run(
    pgs: Sequence[PageText],
    llm: Any,
    settings: Settings | None = None,
    images: dict[int, bytes] | None = None,
) -> ExtractOutcome:
    return asyncio.run(extract_document(pgs, images or {}, llm, settings or cfg()))


class EchoLLM:
    """Answers by content: one line item per row ID it was sent; header invoice_number when
    page 1 is in the call, total when `last` is. `overflow(pages, rows, images)` returns an
    (estimate, limit) pair to raise LLMContextOverflow; `fail(pages)` returns an error to raise.
    """

    name = "echo"

    def __init__(
        self,
        last: int = 0,
        overflow: Callable[[list[int], int, int], tuple[int, int] | None] = lambda *_: None,
        fail: Callable[[list[int]], Exception | None] = lambda _: None,
        document_type: str = "invoice",
    ) -> None:
        self.last, self.overflow, self.fail = last, overflow, fail
        self.document_type = document_type
        self.attempts: list[tuple[list[int], int, int]] = []  # (pages, rows, images) per call
        self.texts: list[str] = []

    async def complete[T: BaseModel](
        self,
        *,
        stage: Stage,
        system: str,
        text: str,
        images: Sequence[bytes] = (),
        schema: type[T],
        expected_items: int | None = None,
    ) -> LLMResult[T]:
        ids = re.findall(r"\[(p\d+l\d+)\]", text)
        pgs = pages_in(text)
        self.attempts.append((pgs, len(ids), len(images)))
        self.texts.append(text)
        if (o := self.overflow(pgs, len(ids), len(images))) is not None:
            raise LLMContextOverflow(estimate=o[0], limit=o[1])
        if (err := self.fail(pgs)) is not None:
            raise err
        values: dict[str, Any] = {}
        if 1 in pgs:
            values["invoice_number"] = StrField(raw_text="A1", evidence=["p1l1"], value="A1")
        if self.last in pgs:
            values["total"] = NumField(raw_text="10", evidence=[f"p{self.last}l1"], value=10.0)
        out = InvoiceExtraction(
            document_type=self.document_type,
            fields=null_fields(**values),
            line_items=[item(i) for i in ids],
        )
        return LLMResult[T](
            parsed=out,
            model="echo",
            input_tokens=0,
            output_tokens=0,
            cache_read_tokens=0,
            latency_ms=0,
            cost_usd=None,
        )


def evidence(out: InvoiceExtraction) -> list[str]:
    return [i.evidence[0] if i.evidence else (i.description or "") for i in out.line_items]


# ---------------------------------------------------------------- brief tests


def test_short_document_is_one_call() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(3), llm)
    assert len(llm.calls) == 1


def test_ten_pages_is_one_header_and_three_item_calls() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(10), llm)
    assert len(llm.calls) == 4
    assert pages_seen(llm)[0] == [1, 2, 9, 10]
    assert pages_seen(llm)[1:] == [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10]]


def test_duplicate_rows_across_chunks_are_dropped_and_order_kept() -> None:
    llm = FakeLLM({"extract": [HEADER, items("p4l9", "p2l5"), items("p4l9", "p6l1"), items()]})
    out, _, _ = run(pages(10), llm)
    assert evidence(out) == ["p2l5", "p4l9", "p6l1"]


def test_other_documents_carry_no_values() -> None:
    llm = FakeLLM(
        {"extract": extraction(document_type="other", total=99, line_items=[item("p1l1")])}
    )
    out, _, _ = run(pages(3), llm)
    assert out.fields.total.value is None and out.line_items == []
    assert all(getattr(out.fields, n).evidence == [] for n in HeaderFields.model_fields)


def test_image_cap() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(12), llm, cfg(EXTRACT_SINGLE_CALL_PAGES=20), {n: png(n) for n in range(1, 13)})
    assert images_seen(llm)[0] == [png(n) for n in range(1, 9)]


# ---------------------------------------------------------------- shape of calls


def test_header_fields_come_from_header_call_and_items_from_chunks() -> None:
    llm = EchoLLM(last=10)
    out, results, log = run(pages(10), llm)
    assert out.fields.invoice_number.value == "A1" and out.fields.total.value == 10.0
    assert evidence(out) == [f"p{n}l1" for n in range(1, 11)]  # header's own items discarded
    assert len(results) == 4 and log == []


def test_item_calls_carry_the_instruction_after_the_document() -> None:
    llm = EchoLLM()
    run(pages(10), llm)
    assert "return only line items" not in llm.texts[0].lower()
    for text in llm.texts[1:]:
        tail = text.split("</document>", 1)[1]
        assert "return only line items printed on these pages" in tail.lower()


def test_other_header_skips_item_calls() -> None:
    llm = EchoLLM(document_type="other")
    out, _, _ = run(pages(10), llm)
    assert len(llm.attempts) == 1 and out.line_items == [] and out.document_type == "other"


def test_header_pages_are_not_repeated_on_a_three_page_long_document() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(3), llm, cfg(EXTRACT_SINGLE_CALL_PAGES=2))
    assert pages_seen(llm)[0] == [1, 2, 3]
    assert llm.calls[0]["text"].count("[p2l1]") == 1  # type: ignore[attr-defined]


def test_single_call_keeps_model_item_order() -> None:
    llm = FakeLLM({"extract": items("p2l1", "p1l1")})
    out, _, _ = run(pages(3), llm)
    assert evidence(out) == ["p2l1", "p1l1"]


def test_evidence_less_items_follow_their_chunks_evidenced_items() -> None:
    chunk1 = extraction(
        line_items=[
            item(desc="X"),
            item("p3l1"),
            item("bogus", desc="Y"),
            item("p1l1"),
            item(desc="Z"),
        ]
    )
    llm = FakeLLM({"extract": [HEADER, chunk1, items("p5l1"), items()]})
    out, _, _ = run(pages(10), llm)
    assert evidence(out) == ["p1l1", "p3l1", "X", "bogus", "Z", "p5l1"]


def test_merge_orders_pages_numerically() -> None:
    llm = FakeLLM({"extract": [HEADER, items(), items(), items("p10l1", "p9l2")]})
    out, _, _ = run(pages(10), llm)
    assert evidence(out) == ["p9l2", "p10l1"]


# ---------------------------------------------------------------- many items (task 14b)


def test_dense_page_is_split_in_halves_after_an_unchanged_header_call() -> None:
    llm = EchoLLM(last=1)
    out, results, log = run([page(1, rows=[ITEM_ROW] * 60)], llm)
    assert [a[1] for a in llm.attempts] == [60, 30, 30]  # header sees the whole page
    assert "return only line items" not in llm.texts[0].lower()
    assert all("return only line items" in t.lower() for t in llm.texts[1:])
    assert evidence(out) == [f"p1l{n}" for n in range(1, 61)]  # header's 60 discarded
    assert out.fields.invoice_number.value == "A1" and len(results) == 3 and log == []


def test_halves_merge_in_printed_order() -> None:
    llm = FakeLLM({"extract": [HEADER, items("p1l45", "p1l31"), items("p1l2", "p1l1")]})
    out, _, _ = run([page(1, rows=[ITEM_ROW] * 60)], llm)
    assert len(llm.calls) == 3
    assert evidence(out) == ["p1l1", "p1l2", "p1l31", "p1l45"]


def test_short_document_with_many_items_chunks_by_four_pages() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(6, rows=[ITEM_ROW] * 10), llm)  # 60 items, no page over 40
    assert pages_seen(llm) == [[1, 2, 3, 4, 5, 6], [1, 2, 3, 4], [5, 6]]


def test_pages_pack_into_item_calls_of_at_most_forty_items() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(3, rows=[ITEM_ROW] * 20), llm)
    assert pages_seen(llm) == [[1, 2, 3], [1, 2], [3]]


def test_gate_shaped_document_gets_one_item_call_per_page() -> None:
    # synth-0047/0263: 4 pages of ~32 item lines; one 4-page item call carried all of them
    llm = EchoLLM(last=4)
    out, results, log = run(pages(4, rows=[ITEM_ROW] * 32), llm)
    assert [a[0] for a in llm.attempts] == [[1, 2, 3, 4], [1], [2], [3], [4]]
    assert all(a[1] <= 40 for a in llm.attempts[1:])
    assert evidence(out) == [f"p{n}l{i}" for n in range(1, 5) for i in range(1, 33)]
    assert out.fields.total.value == 10.0 and len(results) == 5 and log == []


def test_packed_calls_merge_in_order_and_drop_duplicates() -> None:
    llm = FakeLLM(
        {
            "extract": [
                HEADER,
                items("p1l9", "p1l2"),
                items("p1l9", "p2l5"),
                items("p4l1"),
                items("p3l7", "p4l1"),
            ]
        }
    )
    out, _, _ = run(pages(4, rows=[ITEM_ROW] * 32), llm)
    assert len(llm.calls) == 5
    assert evidence(out) == ["p1l2", "p1l9", "p2l5", "p3l7", "p4l1"]


def test_page_over_eighty_items_splits_into_calls_of_at_most_forty() -> None:
    llm = EchoLLM()
    run([page(1, rows=[ITEM_ROW] * 100)], llm)
    assert [a[1] for a in llm.attempts] == [100, 34, 34, 32]


def test_forty_items_stay_one_call() -> None:
    llm = FakeLLM({"extract": HEADER})
    run([page(1, rows=[ITEM_ROW] * 40)], llm)
    assert len(llm.calls) == 1


def test_dense_page_in_a_long_document_is_split_and_its_pieces_packed() -> None:
    pgs = pages(10)
    pgs[4] = page(5, rows=[ITEM_ROW] * 50)
    llm = EchoLLM()
    out, _, _ = run(pgs, llm)
    assert [a[0] for a in llm.attempts[1:]] == [[1, 2, 3, 4], [5], [5, 6, 7, 8], [9, 10]]
    assert [a[1] for a in llm.attempts[2:4]] == [25, 28]
    want = [f"p{n}l1" for n in range(1, 5)] + [f"p5l{n}" for n in range(1, 51)]
    assert evidence(out) == want + [f"p{n}l1" for n in range(6, 11)]


# ---------------------------------------------------------------- images and hints


def mixed() -> list[PageText]:
    return [page(n, source="ocr" if n % 2 else "text_layer") for n in range(1, 5)]


IMAGES = {n: png(n) for n in range(1, 5)}


def test_local_default_sends_only_ocr_page_images() -> None:
    llm = FakeLLM({"extract": HEADER})
    s = Settings(LLM_PROVIDER="local")
    assert send_images_mode(s) == "ocr_pages"
    run(mixed(), llm, s, IMAGES)
    assert images_seen(llm)[0] == [png(1), png(3)]


@pytest.mark.parametrize(
    "kw,want",
    [
        ({}, [1, 2, 3, 4]),  # cloud default: always
        ({"LLM_PROVIDER": "local", "EXTRACT_SEND_IMAGES": "always"}, [1, 2, 3, 4]),
        ({"EXTRACT_SEND_IMAGES": "ocr_pages"}, [1, 3]),
        ({"LLM_PROVIDER": "local", "EXTRACT_SEND_IMAGES": "never"}, []),
    ],
)
def test_images_per_mode(kw: dict[str, str], want: list[int]) -> None:
    llm = FakeLLM({"extract": HEADER})
    run(mixed(), llm, cfg(**kw), IMAGES)
    assert images_seen(llm)[0] == [png(n) for n in want]


def test_chunk_calls_get_their_own_pages_images() -> None:
    llm = FakeLLM({"extract": HEADER})
    run(pages(10), llm, images={n: png(n) for n in range(1, 11)})
    assert images_seen(llm) == [
        [png(n) for n in (1, 2, 9, 10)],
        [png(n) for n in (1, 2, 3, 4)],
        [png(n) for n in (5, 6, 7, 8)],
        [png(9), png(10)],
    ]


def test_expected_items_counts_numbered_rows_with_minimum_five() -> None:
    numbered = [ITEM_ROW, "Widget 2 10 20", "Consulting 3 h 150 450", "Item 1,234", "$1,000"]
    words = ["Thank you", "Bill to", "Description  Qty  Amount"]
    llm = FakeLLM({"extract": HEADER})
    run([page(1, rows=numbered * 2 + words)], llm)
    assert llm.calls[0]["expected_items"] == 10  # errs high: every numbered row counts
    run([page(1, rows=numbered[:2] + words)], llm)
    assert llm.calls[1]["expected_items"] == 5


# ---------------------------------------------------------------- context overflow (R19)


def test_overflow_retries_without_images() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (40000, 32768) if i else None)
    out, results, log = run(pages(3), llm, images={n: png(n) for n in range(1, 4)})
    assert [a[2] for a in llm.attempts] == [3, 0]
    assert len(results) == 1 and len(out.line_items) == 3
    assert log == ["pages 1-3: context overflow, retried without images"]


def test_overflow_without_images_splits_in_halves() -> None:
    llm = EchoLLM(last=4, overflow=lambda p, r, i: (40000, 32768) if i or len(p) > 2 else None)
    out, results, log = run(pages(4), llm, images={n: png(n) for n in range(1, 5)})
    assert [a[0] for a in llm.attempts] == [[1, 2, 3, 4], [1, 2, 3, 4], [1, 2], [3, 4]]
    assert [a[2] for a in llm.attempts] == [4, 0, 0, 0]
    assert evidence(out) == ["p1l1", "p2l1", "p3l1", "p4l1"]
    assert out.fields.invoice_number.value == "A1" and out.fields.total.value == 10.0
    assert len(results) == 2
    assert log[1] == "pages 1-4: context overflow, split in halves"


def test_halved_header_takes_totals_from_the_last_part() -> None:
    page_total = NumField(raw_text="40", evidence=["p2l1"], value=40.0)
    real_total = NumField(raw_text="99", evidence=["p4l1"], value=99.0)
    first = extraction().model_copy(update={"fields": null_fields(total=page_total)})
    last = extraction().model_copy(update={"fields": null_fields(total=real_total)})
    overflow = LLMContextOverflow(estimate=40000, limit=32768)
    llm = FakeLLM({"extract": [overflow, first, last]})
    out, _, _ = run(pages(4), llm)
    assert pages_seen(llm)[1:] == [[1, 2], [3, 4]]
    assert out.fields.total.value == 99.0


def test_halving_recurses_down_to_one_page() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (40000, 32768) if len(p) > 1 else None)
    out, results, _log = run(pages(3), llm)
    assert [a[0] for a in llm.attempts] == [[1, 2, 3], [1], [2, 3], [2], [3]]
    assert evidence(out) == ["p1l1", "p2l1", "p3l1"] and len(results) == 3


def test_single_page_overflow_is_cut_to_its_first_lines() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (r * 100, 800) if r > 8 else None)
    out, _results, log = run([page(1, rows=[ITEM_ROW] * 20)], llm)
    assert [a[1] for a in llm.attempts] == [20, 7]
    assert evidence(out) == [f"p1l{n}" for n in range(1, 8)]
    assert log == ["page 1: context overflow, cut to first 7 of 20 lines"]


def test_line_cut_shrinks_until_it_fits_when_the_estimate_is_useless() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (801, 800) if r > 8 else None)
    run([page(1, rows=[ITEM_ROW] * 20)], llm)
    assert [a[1] for a in llm.attempts] == [20, 15, 11, 8]


def test_nothing_fitting_at_all_fails_permanently() -> None:
    llm = EchoLLM(overflow=lambda *_: (900, 800))
    with pytest.raises(PermanentError, match="llm_context_overflow"):
        run([page(1, rows=[ITEM_ROW] * 4)], llm)
    assert len(llm.attempts) < 10


def test_page_that_never_fits_is_skipped_and_its_neighbours_kept() -> None:
    llm = EchoLLM(last=3, overflow=lambda p, r, i: (900, 800) if 2 in p else None)
    out, _results, log = run(pages(3), llm)
    assert [a[0] for a in llm.attempts] == [[1, 2, 3], [1], [2, 3], [2], [3]]
    assert evidence(out) == ["p1l1", "p3l1"] and out.fields.total.value == 10.0
    assert "page 2: context overflow, page skipped" in log


def test_chunk_page_that_never_fits_only_loses_that_page() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (900, 800) if 6 in p else None)
    out, _, log = run(pages(10), llm)
    assert evidence(out) == [f"p{n}l1" for n in range(1, 11) if n != 6]
    assert "page 6: context overflow, page skipped" in log


@pytest.mark.parametrize("failing", [[7, 8], [5, 6]])
def test_failing_half_keeps_the_half_that_answered(failing: list[int]) -> None:
    llm = EchoLLM(
        overflow=lambda p, r, i: (40000, 32768) if p == [5, 6, 7, 8] else None,
        fail=lambda p: LLMRefused() if p == failing else None,
    )
    out, results, log = run(pages(10), llm)
    assert evidence(out) == [f"p{n}l1" for n in range(1, 11) if n not in failing]
    assert [a[0] for a in llm.attempts if a[0] in ([5, 6], [7, 8])] == [[5, 6], [7, 8]]
    assert f"pages {failing[0]}-{failing[1]}: line items failed (llm_refused)" in log
    assert len(results) == 4  # header, chunks 1-4 and 9-10, the half that answered


def test_failing_half_of_the_header_fails_the_document() -> None:
    llm = EchoLLM(
        overflow=lambda p, r, i: (40000, 32768) if p == [1, 2, 9, 10] else None,
        fail=lambda p: LLMInvalidOutput() if p == [9, 10] else None,
    )
    with pytest.raises(LLMInvalidOutput):
        run(pages(10), llm)


def test_chunk_overflow_degrades_without_touching_other_chunks() -> None:
    llm = EchoLLM(overflow=lambda p, r, i: (40000, 32768) if p == [5, 6, 7, 8] else None)
    out, _results, log = run(pages(10), llm)
    assert evidence(out) == [f"p{n}l1" for n in range(1, 11)]
    assert "pages 5-8: context overflow, split in halves" in log


# ---------------------------------------------------------------- failures and concurrency


@pytest.mark.parametrize("err", [LLMRefused(), LLMInvalidOutput()])
def test_failed_chunk_keeps_the_others(err: Exception) -> None:
    llm = EchoLLM(fail=lambda p: err if p == [5, 6, 7, 8] else None)
    out, _results, log = run(pages(10), llm)
    assert evidence(out) == ["p1l1", "p2l1", "p3l1", "p4l1", "p9l1", "p10l1"]
    assert log == [f"pages 5-8: line items failed ({err})"]


def test_header_failure_fails_the_document() -> None:
    llm = EchoLLM(fail=lambda p: LLMRefused() if p == [1, 2, 9, 10] else None)
    with pytest.raises(LLMRefused):
        run(pages(10), llm)
    assert len(llm.attempts) == 1


def test_other_transient_errors_in_a_chunk_propagate() -> None:
    llm = EchoLLM(fail=lambda p: TransientError("llm_unavailable") if p == [9, 10] else None)
    with pytest.raises(TransientError, match="llm_unavailable"):
        run(pages(10), llm)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_chunk_calls_are_bounded_by_llm_concurrency(limit: int) -> None:
    llm = FakeLLM({"extract": HEADER}, delay=0.01)
    run(pages(24), llm, cfg(LLM_CONCURRENCY=limit))
    assert len(llm.calls) == 7 and llm.peak == limit


def test_notes_carry_no_document_content() -> None:
    content = "ACME Widget 4242.42"
    llm = EchoLLM(
        overflow=lambda p, r, i: (40000, 32768) if i or (len(p) > 1 and 7 in p) else None,
        fail=lambda p: LLMRefused() if p == [9, 10] else None,
    )
    _, _results, log = run(pages(10, rows=[content]), llm, images={n: png(n) for n in range(1, 11)})
    assert log and not any("ACME" in n or "4242" in n for n in log)
