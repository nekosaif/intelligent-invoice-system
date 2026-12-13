"""Split a file's page stream into documents (spec §6 "Segmentation rules").

Per adjacent page pair: page "x of y" counters, then invoice numbers, then (only when both are
unclear) one LLM call on the last 40 lines of A and the first 40 of B. A blank page is a
separator: it ends the document, belongs to neither neighbour and is listed in `skipped_pages`.

For Task 18 (workflow):
- Blank pages are excluded from segment ranges and listed in `Segment.skipped_pages` (of the
  document they follow; leading blanks: the first document). One exception: when the content
  pages on both sides carry consistent "x of N" counters (same N, y > x) the blank is inside the
  document, so the range spans it and it is still listed in `skipped_pages`.
- A file whose pages are all blank yields []. The workflow must still create a file status for
  it and not crash.
- `Boundary.method` can be "blank_page" (confidence 0.7, so neighbours get `uncertain_split`);
  Task 18 must accept it when it persists boundaries.
"""

import asyncio
import itertools
import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMProvider, LLMRefused
from docintel.ai.schema import PairVerdict
from docintel.config import get_settings
from docintel.pipeline.layout import render_layout_text, wrap_document
from docintel.types import PageText

CONFIDENCE = {
    "page_x_of_y": 0.98,
    "invoice_number": 0.95,
    "llm": 0.75,
    "llm_continuation_cue": 0.95,  # the LLM joined, and a continuation cue backs it (B3)
    "blank_page": 0.7,
}  # unknown whether the blank splits; flag it
UNCERTAIN_BELOW = 0.8  # spec §8 uncertain_split
FAILED_PAIR_CONFIDENCE = 0.5
CONTEXT_LINES = 40


class Boundary(BaseModel):
    after_page: int
    method: Literal["page_x_of_y", "invoice_number", "llm", "blank_page"]
    split: bool
    confidence: float
    note: str | None = None


class Segment(BaseModel):
    page_from: int
    page_to: int
    boundaries: list[Boundary]  # every boundary inside this document or touching its edges
    uncertain_split: bool
    skipped_pages: list[int]  # blank separator pages that follow it (leading blanks: first doc)


_PAGE = re.compile(r"(?i)\bpage\s*(\d+)\s*(?:of|/)\s*(\d+)")
_LABEL = (
    r"(?:(?:invoice|(?:credit|debit)\s*note)\s*(?:n(?:o|r|um(?:ber)?)|#)|[cd]n\s*(?:no|nr|#)|inv\.?\s*(?:no|nr|#)|bill\s*(?:no|#)"
    r"|facture\s*n[°o]?|rechnung\s*(?:nr|nummer)"
    # fix round 1: "Invoice: A-2042", "Rechnungs-Nr.", "Beleg-Nr.", "N° de facture"
    r"|invoice(?=\s*:)|rechnungs-?\s*(?:nr|nummer)|beleg-?\s*(?:nr|nummer)|n[°o]\s*de\s*facture)"
)
_AFTER_LABEL = re.compile(rf"(?i)\b{_LABEL}(?![A-Za-z])[\s.:#°]*(?P<rest>.*)$")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_\-.]*")
_DATE = re.compile(r"\d{1,4}([/.\-])\d{1,2}\1\d{1,4}")
_NOT_NUMBER = re.compile(r"\d{1,3}/\d{1,3}|\d+[.,]\d{2}")  # page counter, amount like 100.00
_MONTH_OR_OF = re.compile(
    r"(?i)\s*(?:of\s*\d|/\s*\d|(?:jan|feb|f[eé]v|m[aä]r|apr|avr|ma[iy]|jun|juin|jul|juil|aug|ao[uû]"
    r"|sep|okt|oct|nov|de[cz]|d[eé]c)[a-zäéû]*\b)"
)


# B3 continuation cues (code, not model); a cue only ever raises the confidence of an LLM
# join verdict (fix round 1).
# - repeated_table_header: B opens (first or second line) with the column header of A's item
#   table. A table header is a digit-free line of 2+ words with an item row (2+ numbers, one
#   of them an amount like 20.00) on one of the next 2 lines, so a letterhead above an address
#   is none. On A the
#   header is A's first line (A itself a continuation) or below A's top block (line 4 on), and
#   A's item rows run to its last 2 lines: A's table is cut by the page break, not closed by a
#   total. A new invoice prints letterhead, number and bill-to before its table (dev set: its
#   header is at line 3 or later in all 41 same-template invoice pairs).
# - continued_marker: an explicit "continued on", "(continued)", carried / brought forward,
#   "Übertrag", "Fortsetzung", "(suite)", "à reporter" line. A bare "continued" is not one
#   ("Thank you for your continued business").
_CONTINUED = re.compile(
    r"(?i)(?:\bcontinued\s+(?:on|from|overleaf)\b|\(\s*continued\s*\)|\bcont'd\b"
    r"|\b(?:carried|brought)\s+forward\b|\bübertrag\b|\bfortsetzung\b|\(\s*suite\s*\)"
    r"|\bsuite\s+(?:page|au\s+verso)\b|\bà\s+reporter\b|\breport[ée]\b)"
)
_NUMBERS = re.compile(r"\d[\d.,]*")
_AMOUNT = re.compile(r"\d[.,]\d{2}(?!\d)")
_TOP = 3  # lines of a page's top block (letterhead, address) where no table header counts


def _item_row(text: str) -> bool:
    return len(_NUMBERS.findall(text)) >= 2 and bool(_AMOUNT.search(text))


def _table_headers(page: PageText, first: bool = True) -> dict[str, int]:
    """Table header text -> its line index. A header on line 1 needs an item row right below it
    (a continuation page opening with its table; a name above an address and a totals block
    is no header). first=False skips the rest of the page's top block."""
    texts = [" ".join(ln.text.split()).casefold() for ln in page.lines]
    return {
        t: k
        for k, t in enumerate(texts)
        if len(t.split()) >= 2 and not any(c.isdigit() for c in t)
        # on line 1 the next line is an item row; lower down a left-column line may sit between
        and (_item_row(texts[1]) if k == 0 and len(texts) > 1
             else k > 0 and any(map(_item_row, texts[k + 1 : k + 3])))
        and (first or k == 0 or k >= _TOP)
    }  # fmt: skip


def continuation_cue(a: PageText, b: PageText) -> str | None:
    """Why B visibly continues A, or None. Never when B prints its own labelled number."""
    if find_invoice_numbers(b):
        return None
    rows = [k for k, ln in enumerate(a.lines) if _item_row(ln.text)]
    runs_on = bool(rows) and rows[-1] >= len(a.lines) - 2
    if runs_on and set(_table_headers(a, first=False)) & set(_table_headers(_head(b, 3))):
        return "repeated_table_header"
    if any(_CONTINUED.search(ln.text) for ln in [*_tail(a, 5).lines, *_head(b, 5).lines]):
        return "continued_marker"
    return None


def find_page_x_of_y(page: PageText) -> tuple[int, int] | None:
    for line in page.lines:
        m = _PAGE.search(line.text)
        if m and 1 <= int(m[1]) <= int(m[2]):
            return int(m[1]), int(m[2])
    return None


def _number_token(text: str) -> str | None:
    m = _TOKEN.match(text.strip())
    if not m:
        return None
    tok = m[0].rstrip(".-/_")
    # a real number has a digit; dates, amounts, counters, "12 May 2026", "1 of 2" and the word
    # after a bare label ("Date") are not numbers
    if (
        len(tok) < 2
        or not any(c.isdigit() for c in tok)
        or _DATE.fullmatch(tok)
        or _NOT_NUMBER.fullmatch(tok)
        or _MONTH_OR_OF.match(text.strip()[m.end() :])
    ):
        return None
    return tok


def find_invoice_numbers(page: PageText) -> list[str]:
    """Every labelled number on the page, same line or (if empty there) the next one."""
    out: list[str] = []
    texts = [ln.text for ln in page.lines]
    for i, text in enumerate(texts):
        m = _AFTER_LABEL.search(text)
        if not m:
            continue
        rest = m["rest"]
        if not rest.strip():
            rest = next((t for t in texts[i + 1 :] if t.strip()), "")
        if (tok := _number_token(rest)) is not None:
            out.append(tok)
    return out


def find_invoice_number(page: PageText) -> str | None:
    """The first labelled invoice number on the page, or None."""
    return next(iter(find_invoice_numbers(page)), None)


def _norm(number: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", number.upper())


def rule_verdict(a: PageText, b: PageText) -> Boundary | None:
    """Spec §6 rules 1-2 for the pair (a, b); None means unclear."""
    after = a.page_no
    pb = find_page_x_of_y(b)
    if pb and pb[0] == 1:
        return Boundary(
            after_page=after, method="page_x_of_y", split=True, confidence=CONFIDENCE["page_x_of_y"]
        )
    pa = find_page_x_of_y(a)
    if pa and pb and pa[1] == pb[1] and pb[0] == pa[0] + 1:
        return Boundary(
            after_page=after,
            method="page_x_of_y",
            split=False,
            confidence=CONFIDENCE["page_x_of_y"],
        )
    # A page can hold several numbers (statements): decide only when each has exactly one.
    na = {_norm(n) for n in find_invoice_numbers(a)} - {""}
    nb = {_norm(n) for n in find_invoice_numbers(b)} - {""}
    if len(na) == 1 and len(nb) == 1:
        return Boundary(
            after_page=after,
            method="invoice_number",
            split=na != nb,
            confidence=CONFIDENCE["invoice_number"],
        )
    return None


# C1 (Fable final review A): the number rule joins an invoice and a later credit note, reminder or
# statement that quotes its number ("CREDIT NOTE CN-7 / Re: Invoice No: INV-100"), and the joined
# record kept the later document's values. other_document_pages names such pages; the caller
# routes the document to review with uncertain_split. Routing only: no boundary changes.
# A cue counts only in a page's head (letterhead, title, reference block) and only when the
# document's first page head lacks it, so a repeated header or a multi-page credit note is none.
# A title must open its line ("Payment reminder", "CREDIT NOTE CN-7"); body words do not count.
# ponytail: phrase lists (EN / DE / FR); a reminder printed BEFORE its invoice, a title sharing
# its line with the letterhead, or a title past the head is not caught.
_HEAD_LINES = 10
_TITLES = {
    "credit": r"credit\s*(?:note|memo)|gutschrift|storno\w*|rechnungskorrektur|korrekturrechnung"
    r"|avoir|facture\s+d['\u2019]avoir|note\s+de\s+cr[ée]dit",
    "debit": r"debit\s*note|lastschrift|note\s+de\s+d[ée]bit",
    "reminder": r"(?:payment\s+|first\s+|second\s+|final\s+)?reminder|mahnung|zahlungserinnerung"
    r"|rappel|relance",
    "statement": r"statement|kontoauszug|relev[ée]\s+de\s+compte",
}
_TITLE = {k: re.compile(rf"(?i)^\W*(?:{v})\b") for k, v in _TITLES.items()}
# a line that opens by referring to an invoice: "Re: Invoice No:", "zu Rechnung Nr." (at line start,
# so "Seite 2 zu Rechnung Nr." or "Continuation sheet for Invoice No:" is no reference)
_REFERENCE = re.compile(
    r"(?i)^\W*(?:re|ref|reference|regarding|betreff|betr|bezug|zu|zur|concerne|concernant|for"
    rf"|against)\b\W*(?:our\s+|unsere[rm]?\s+|notre\s+|la\s+|der\s+)?{_LABEL}"
)


def _head_cues(page: PageText) -> set[str]:
    texts = [ln.text for ln in page.lines[:_HEAD_LINES]]
    cues = {k for k, rx in _TITLE.items() if any(rx.search(t) for t in texts)}
    return cues | ({"reference"} if any(_REFERENCE.search(t) for t in texts) else set())


def other_document_pages(pages: Sequence[PageText]) -> list[int]:
    """Pages after a document's first whose head shows a different document (C1 above)."""
    if len(pages) < 2:
        return []
    first = _head_cues(pages[0])
    return [p.page_no for p in pages[1:] if _head_cues(p) - first]


def _is_blank(page: PageText) -> bool:
    return not any(ln.text.strip() for ln in page.lines)


def _tail(page: PageText, n: int) -> PageText:
    return page.model_copy(update={"lines": page.lines[-n:]})


def _head(page: PageText, n: int) -> PageText:
    return page.model_copy(update={"lines": page.lines[:n]})


async def _ask_llm(a: PageText, b: PageText, llm: LLMProvider) -> Boundary:
    text = wrap_document(render_layout_text([_tail(a, CONTEXT_LINES), _head(b, CONTEXT_LINES)]))
    try:
        res = await llm.complete(
            stage="segment",
            system=load_prompt("segment")[0],
            text=text,
            schema=PairVerdict,
            expected_items=1,
        )
    except (LLMRefused, LLMInvalidOutput, LLMContextOverflow) as e:
        # Boundary unknown: join (a headerless page usually continues) but flag it uncertain.
        return Boundary(
            after_page=a.page_no,
            method="llm",
            split=False,
            confidence=FAILED_PAIR_CONFIDENCE,
            note=f"llm_failed:{type(e).__name__}",
        )
    # B3: uncertain_split means real doubt. A join the page's own cues back is certain; a join
    # with nothing to back it stays below UNCERTAIN_BELOW. The LLM's split verdict always
    # stands (fix round 1): a cue never turns a split into a join.
    cue = continuation_cue(a, b) if res.parsed.same_document else None
    return Boundary(
        after_page=a.page_no,
        method="llm",
        split=not res.parsed.same_document,
        confidence=CONFIDENCE["llm_continuation_cue" if cue else "llm"],
        note=f"{cue}: {res.parsed.reason}" if cue else res.parsed.reason,
    )


async def segment(
    pages: Sequence[PageText], llm: LLMProvider, concurrency: int | None = None
) -> list[Segment]:
    sem = asyncio.Semaphore(concurrency or get_settings().LLM_CONCURRENCY)

    async def bounded(a: PageText, b: PageText) -> Boundary:
        async with sem:
            return await _ask_llm(a, b, llm)

    content = [p for p in pages if not _is_blank(p)]
    blanks = [p.page_no for p in pages if _is_blank(p)]
    if not content:
        return []

    # One boundary per adjacent content pair; unclear pairs become concurrent LLM tasks.
    pending: dict[int, asyncio.Task[Boundary]] = {}
    boundaries: list[Boundary | None] = []
    async with asyncio.TaskGroup() as tg:
        for i, (a, b) in enumerate(itertools.pairwise(content)):
            if b.page_no != a.page_no + 1:  # blank page(s) between them
                pa, pb = find_page_x_of_y(a), find_page_x_of_y(b)
                inside = bool(pa and pb and pa[1] == pb[1] and pb[0] > pa[0])
                boundaries.append(
                    Boundary(
                        after_page=a.page_no,
                        method="page_x_of_y" if inside else "blank_page",
                        split=not inside,
                        confidence=CONFIDENCE["page_x_of_y" if inside else "blank_page"],
                        note="blank page inside a counted document" if inside else None,
                    )
                )
            elif (rule := rule_verdict(a, b)) is not None:
                boundaries.append(rule)
            else:
                boundaries.append(None)
                pending[i] = tg.create_task(bounded(a, b))
    resolved = [pending[i].result() if bd is None else bd for i, bd in enumerate(boundaries)]

    segments: list[Segment] = []
    start = 0
    for i in range(len(content)):
        if i + 1 < len(content) and not resolved[i].split:
            continue
        first, last = content[start].page_no, content[i].page_no
        mine = [
            bd
            for j, bd in enumerate(resolved)
            if start - 1 <= j <= i  # pair j sits after content[j]; edges are start-1 and i
        ]
        segments.append(
            Segment(
                page_from=first,
                page_to=last,
                boundaries=mine,
                uncertain_split=any(bd.confidence < UNCERTAIN_BELOW for bd in mine),
                skipped_pages=[],
            )
        )
        start = i + 1
    # Blank pages go to the document they follow; leading blanks to the first document.
    for n in blanks:
        owner = [s for s in segments if s.page_from <= n <= s.page_to]  # blank inside a document
        owner = owner or [s for s in segments if s.page_to < n][-1:] or segments[:1]
        owner[0].skipped_pages.append(n)
    return segments
