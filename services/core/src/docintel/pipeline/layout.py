import itertools
import re
import statistics
from collections.abc import Sequence

from docintel.types import Line, PageText, Span

# Every character str.splitlines() breaks on, plus other C0 controls and DEL. A document line
# holding one of these could otherwise start a forged "[p1l9] ..." row in the prompt.
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
# "<document", "</document", "< / DOCUMENT", the full-width < and / forms, "&lt;/document" ...
# anything a model could read as our delimiter.
_DELIMITER = re.compile(r"(<|\uff1c|&lt;)(?=\s*[/\uff0f]?\s*document)", re.IGNORECASE)
_WIDE_GAP = re.compile(r" {3,}")


def render_layout_text(pages: Sequence[PageText], max_width: int = 160) -> str:
    """One row per line, `[p3l7] <text>`; a blank line and `--- page N ---` between pages.

    A run of 3+ spaces (a gap between printed columns) is rendered as ` | ` (B4): squeezed gaps
    let the model read a description's trailing number as the quantity ("Consulting hour 773  5
    715.61" -> quantity 773, unit price 5). On 12 line-heavy dev invoices (720 rows, local model)
    rows with all three numbers right went from 0.18 (gaps squeezed to 2 spaces) and 0.66 (gaps
    of 4) to 1.00 with the separator, at about the same token count. A row still longer than
    max_width is cut to max_width characters ending in "…". The line ID is never cut.
    """
    rows: list[str] = []
    for i, page in enumerate(pages):
        if i:
            rows += ["", f"--- page {page.page_no} ---"]
        for line in page.lines:
            text = _WIDE_GAP.sub(" | ", _CONTROL.sub(" ", line.text.expandtabs(8)))
            if len(text) > max_width:
                text = text[: max_width - 1] + "…"
            rows.append(f"[{line.id}] {text}")
    return "\n".join(rows)


def wrap_document(text: str) -> str:
    """Put untrusted text in a <document> block it cannot close or reopen (spec §7.3)."""
    safe = _DELIMITER.sub("\\1\u200b", text)  # zero-width space after the "<"
    return f"<document>\n{safe}\n</document>"


_PX_PER_SPACE = 8


def _height(span: Span) -> float:
    return max(span.bbox[3] - span.bbox[1], 1.0)


def _range(span: Span) -> tuple[float, float]:
    return span.bbox[1], span.bbox[1] + _height(span)


def _overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return min(a[1], b[1]) - max(a[0], b[0])


def _same_row(a: tuple[float, float], b: tuple[float, float]) -> bool:
    """B5: the overlap exceeds half of the shorter height AND is at least half of the taller
    one, or one range lies inside the other (a small symbol, a zero-height span). Half of the
    shorter height alone joined a label to a taller block in the next column ("Invoice #" + a
    postcode: 0.57 of one, 0.42 of the other); a label and a larger amount on its baseline
    share exactly half (fix round 1: "Amount payable" 100-125 px, "1,234.00" 80-120 px).
    ponytail: 0.5 is measured, not tuned for slack: 0.48 already re-joins t04's "Invoice
    Date" label to the item-table header on the dev set; lower it only with a fresh diff."""
    overlap = _overlap(a, b)
    short, tall = sorted((a[1] - a[0], b[1] - b[0]))
    inside = (b[0] <= a[0] and a[1] <= b[1]) or (a[0] <= b[0] and b[1] <= a[1])
    return (overlap > 0.5 * short and overlap >= 0.5 * tall) or (inside and overlap > 0)


def _gap(a: Span, b: Span) -> float:
    return max(a.bbox[0] - b.bbox[2], b.bbox[0] - a.bbox[2], 0.0)


def group_lines(spans: Sequence[Span], page_no: int) -> list[Line]:
    """Visual rows. A span joins a row when its vertical range overlaps the row's FIRST span by
    more than half the shorter height (rows never grow, so a chain of slightly lower spans
    cannot merge distant rows; a zero-height span counts as 1 px) AND it sits on the same row
    as its horizontally nearest span in that row (_same_row: more than half of both heights,
    B5), so a label never joins a taller block of the next column while a label and its value
    printed a little lower still do. A span taller than 3x the
    page's median span height (vertical margin text on scans) is a line of its own. Lines run
    top to bottom, spans left to right; the text puts one space per 8 px of horizontal gap (at
    least one) between spans, so columns survive; bbox is the union.
    """
    kept = sorted((s for s in spans if s.text.strip()), key=lambda s: (s.bbox[1], s.bbox[0]))
    tall = 3 * statistics.median(_height(s) for s in kept) if kept else 0.0
    rows: list[list[Span]] = []
    for span in kept:
        mine = _range(span)
        for row in reversed(rows) if _height(span) <= tall else ():
            seed = row[0]  # ponytail: O(rows x row length) scan; spans per page are few
            near = min(row, key=lambda s: _gap(s, span))
            if (
                _height(seed) <= tall
                and _overlap(mine, _range(seed)) > 0.5 * min(_height(span), _height(seed))
                and _same_row(mine, _range(near))
            ):
                row.append(span)
                break
        else:
            rows.append([span])
    lines: list[Line] = []
    for n, row in enumerate(sorted(rows, key=lambda r: min(s.bbox[1] for s in r)), 1):
        row.sort(key=lambda s: s.bbox[0])
        text = row[0].text.strip()
        for prev, cur in itertools.pairwise(row):
            text += " " * max(1, int((cur.bbox[0] - prev.bbox[2]) // _PX_PER_SPACE))
            text += cur.text.strip()
        bbox = (
            min(s.bbox[0] for s in row),
            min(s.bbox[1] for s in row),
            max(s.bbox[2] for s in row),
            max(s.bbox[3] for s in row),
        )
        lines.append(Line(id=f"p{page_no}l{n}", text=text, bbox=bbox, spans=row))
    return lines
