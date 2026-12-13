"""Stage 5, extract (spec §6): numbered lines plus some page images in, one InvoiceExtraction out.

Up to EXTRACT_SINGLE_CALL_PAGES pages: one call. Longer: a header call on the first 2 and last 2
pages (its line items discarded), then line-item calls on 4-page chunks, merged by evidence.
Line-item calls pack pages in order, up to 4 pages and MAX_CALL_ITEMS item rows per call; a page
over MAX_CALL_ITEMS is cut into even pieces. Over MAX_CALL_ITEMS expected items, a short document
goes the same way (its header call still sees every page): the reliability gate saw 60-item
invoices flip between 60/60 and 0/60 in one call.

A context overflow degrades the call that hit it, never the document (R19): retry without
images, then split its pages in halves (down to one page), then cut that page to its first lines,
and skip a page whose first line alone does not fit. Only when nothing fits at all does the
document fail, with PermanentError("llm_context_overflow"). A refused or invalid line-item call
(or half of one) is dropped; the header call failing fails the document.

Returns ExtractOutcome(extraction, results, notes). `notes` lists every degradation and dropped
call, by page numbers and error codes only (never document content); Task 18 persists them.

Caveat (spec §17): a row wrapping across a chunk boundary can come out as two partial items.
"""

import asyncio
import re
from collections.abc import Mapping, Sequence
from typing import Literal, NamedTuple

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import (
    LLMContextOverflow,
    LLMInvalidOutput,
    LLMProvider,
    LLMRefused,
    LLMResult,
)
from docintel.ai.schema import HeaderFields, InvoiceExtraction, LineItem
from docintel.config import Settings
from docintel.errors import PermanentError
from docintel.pipeline.layout import render_layout_text, wrap_document
from docintel.types import Line, PageText

MAX_IMAGES = 8  # per call (spec §18); the local provider caps further, at 4
HEADER_PAGES = 2  # first and last pages sent to the header call
CHUNK_PAGES = 4
ITEMS_ONLY = "Return only line items printed on these pages."
MIN_EXPECTED_ITEMS = 5
MAX_CALL_ITEMS = 40  # expected items one call is trusted with (gate 2)
# ponytail: "item row" = any line holding a number (10, 1,234, 9.99, and dates too). It only
# sizes the local output budget: over-counting is capped by the context, under-counting
# truncates the answer, so it errs high.
_NUMBER = re.compile(r"\d")
TOTALS = ("subtotal", "tax", "total")  # printed last: the last page wins over page totals
_LINE_ID = re.compile(r"p(\d+)l(\d+)")
_NULL: dict[str, object] = {"raw_text": None, "evidence": [], "value": None}

Part = tuple[int, InvoiceExtraction]  # (last page number sent, the call's answer)


class ExtractOutcome(NamedTuple):
    extraction: InvoiceExtraction
    results: list[LLMResult[InvoiceExtraction]]  # every LLM call that answered, header first
    notes: list[str]


def send_images_mode(settings: Settings) -> Literal["always", "ocr_pages", "never"]:
    """EXTRACT_SEND_IMAGES as used (config.py applies the local "ocr_pages" default, R19)."""
    return settings.EXTRACT_SEND_IMAGES


def _where(pages: Sequence[PageText]) -> str:
    nums = [p.page_no for p in pages]
    if len(nums) == 1:
        return f"page {nums[0]}"
    if nums == list(range(nums[0], nums[-1] + 1)):
        return f"pages {nums[0]}-{nums[-1]}"
    return "pages " + ",".join(map(str, nums))


def _expected_items(pages: Sequence[PageText]) -> int:
    return max(MIN_EXPECTED_ITEMS, sum(map(_rows, pages)))


def _rows(p: PageText) -> int:
    return sum(1 for line in p.lines if _NUMBER.search(line.text))


def _pieces(p: PageText) -> list[PageText]:
    """The page, or its lines cut into the fewest pieces of at most MAX_CALL_ITEMS item rows."""
    rows = _rows(p)
    if rows <= MAX_CALL_ITEMS:
        return [p]
    size = -(-rows // -(-rows // MAX_CALL_ITEMS))  # even pieces: 100 rows -> 34, 34, 32
    cuts: list[list[Line]] = [[]]
    n = 0
    for line in p.lines:
        numbered = bool(_NUMBER.search(line.text))
        if numbered and n == size:  # cut before the next item row
            cuts.append([])
            n = 0
        cuts[-1].append(line)
        n += numbered
    return [p.model_copy(update={"lines": c}) for c in cuts]


def _item_chunks(pages: Sequence[PageText]) -> list[list[PageText]]:
    """Pages (or page pieces) packed in order into calls of at most CHUNK_PAGES pages and
    MAX_CALL_ITEMS item rows each."""
    chunks: list[list[PageText]] = []
    for piece in (x for p in pages for x in _pieces(p)):
        last = chunks[-1] if chunks else []
        if last and len(last) < CHUNK_PAGES and sum(map(_rows, [*last, piece])) <= MAX_CALL_ITEMS:
            last.append(piece)
        else:
            chunks.append([piece])
    return chunks


def _merge_fields(parts: list[Part]) -> HeaderFields:
    """Each header field from the first part (in page order) that has a value; subtotal, tax and
    total from the last one, so a page total or carried-forward figure cannot shadow them."""
    first = parts[0][1].fields
    return HeaderFields.model_validate(
        {
            name: next(
                (
                    f
                    for _, e in (parts[::-1] if name in TOTALS else parts)
                    if (f := getattr(e.fields, name)).value is not None
                ),
                getattr(first, name),
            )
            for name in HeaderFields.model_fields
        }
    )


def _merge_items(parts: list[Part]) -> list[LineItem]:
    """(page, line) order of each item's first evidence ID; an item with no (parseable) evidence
    goes after its own call's evidenced items. An evidence set seen before is dropped."""
    if len(parts) == 1:
        return parts[0][1].line_items  # one call: the model's printed order stands
    keyed: list[tuple[tuple[int, float], LineItem]] = []
    for last_page, ext in parts:
        for it in ext.line_items:
            m = _LINE_ID.fullmatch(it.evidence[0]) if it.evidence else None
            keyed.append(((int(m[1]), int(m[2])) if m else (last_page, float("inf")), it))
    keyed.sort(key=lambda k: k[0])  # stable: ties keep call order
    kept: list[LineItem] = []
    seen: set[frozenset[str]] = set()
    for _, it in keyed:
        ev = frozenset(it.evidence)
        if ev and ev in seen:
            continue
        seen.add(ev)
        kept.append(it)
    return kept


async def extract_document(
    pages: Sequence[PageText],
    images: Mapping[int, bytes],
    llm: LLMProvider,
    settings: Settings,
) -> ExtractOutcome:
    system, _ = load_prompt("extract")
    mode = send_images_mode(settings)
    sem = asyncio.Semaphore(settings.LLM_CONCURRENCY)
    results: list[LLMResult[InvoiceExtraction]] = []
    notes: list[str] = []

    async def call(part: Sequence[PageText], instruction: str, with_images: bool) -> list[Part]:
        imgs = [
            images[p.page_no]
            for p in part
            if with_images
            and p.page_no in images
            and (mode == "always" or (mode == "ocr_pages" and p.source == "ocr"))
        ][:MAX_IMAGES]
        text = wrap_document(render_layout_text(part))
        if instruction:
            text += f"\n\n{instruction}"  # after the document: the prompt honours it there
        try:
            async with sem:  # only around the leaf call: degraded retries nest inside `call`
                r = await llm.complete(
                    stage="extract",
                    system=system,
                    text=text,
                    images=imgs,
                    schema=InvoiceExtraction,
                    expected_items=_expected_items(part),
                )
        except LLMContextOverflow as e:
            overflow = e
        else:
            results.append(r)
            return [(part[-1].page_no, r.parsed)]
        where = _where(part)
        if imgs:
            notes.append(f"{where}: context overflow, retried without images")
            return await call(part, instruction, with_images=False)
        if len(part) > 1:
            notes.append(f"{where}: context overflow, split in halves")
            mid = len(part) // 2
            # ponytail: halves run one after the other; only degraded calls pay for it.
            parts: list[Part] = []
            for half in (part[:mid], part[mid:]):
                try:
                    parts += await call(half, instruction, with_images=False)
                except (LLMRefused, LLMInvalidOutput) as e:
                    if not instruction:  # header or single call: the document fails
                        raise
                    notes.append(f"{_where(half)}: line items failed ({e.code})")
            return parts
        lines = part[0].lines
        # The estimate's ratio first; at least a quarter off each time, so the loop ends.
        n = min(len(lines) * overflow.limit * 9 // (10 * max(overflow.estimate, 1)),
                len(lines) * 3 // 4)  # fmt: skip
        if n < 1:
            notes.append(f"{where}: context overflow, page skipped")
            return []
        notes.append(f"{where}: context overflow, cut to first {n} of {len(lines)} lines")
        cut = part[0].model_copy(update={"lines": lines[:n]})
        return await call([cut], instruction, with_images=False)

    short = len(pages) <= settings.EXTRACT_SINGLE_CALL_PAGES
    if short and _expected_items(pages) <= MAX_CALL_ITEMS:
        parts = await call(pages, "", with_images=True)
        if not parts:
            raise PermanentError("llm_context_overflow")  # not one line fits
        item_parts = parts
    else:
        ends = pages if short else [*pages[:HEADER_PAGES], *pages[-HEADER_PAGES:]]
        head = list({p.page_no: p for p in ends}.values())  # no page twice
        parts = await call(head, "", with_images=True)  # raises: the document fails
        if not parts:
            raise PermanentError("llm_context_overflow")
        item_parts = []
        if parts[0][1].document_type != "other":
            chunks = _item_chunks(pages)
            outcomes = await asyncio.gather(
                *(call(c, ITEMS_ONLY, with_images=True) for c in chunks), return_exceptions=True
            )
            for chunk, got in zip(chunks, outcomes, strict=True):
                if isinstance(got, LLMRefused | LLMInvalidOutput):
                    notes.append(f"{_where(chunk)}: line items failed ({got.code})")
                elif isinstance(got, BaseException):
                    raise got
                else:
                    item_parts += got

    document_type = parts[0][1].document_type
    if document_type == "other":
        out = InvoiceExtraction(
            document_type="other",
            fields=HeaderFields.model_validate(dict.fromkeys(HeaderFields.model_fields, _NULL)),
            line_items=[],
        )
    else:
        out = InvoiceExtraction(
            document_type=document_type,
            fields=_merge_fields(parts),
            line_items=_merge_items(item_parts),
        )
    return ExtractOutcome(out, results, notes)
