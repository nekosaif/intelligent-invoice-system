"""The visible-text guarantee (ruling R29, contracts §7): what a reader sees on the page image.

A text layer can lie (a ToUnicode map that turns a drawn "1" into "9"), so every value grounded on
a text_layer line is checked against the page image: the cited lines are cropped from the stored
page PNG (padded), stacked into one strip per document, OCR'd once with rotation off, and the
OCR spans are mapped back to the cited line IDs. Always one crop per cited line, never a whole
page (I2: RapidOCR on a whole 300 DPI page split "13 192,49" into "13 192, 49" or dropped a
leading digit group, so honest values were nulled; the same lines cropped read correctly).
The caller re-runs ground_field on the returned lines: agree keeps the value, disagree nulls it.

Strips stay under STRIP_MAX_PIXELS (the OCR service caps input at 16 MP), so a document citing
many large pages may need more than one OCR call.
"""

import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from PIL import Image

from docintel.clients.ocr import OcrClient
from docintel.limits import admit
from docintel.pipeline.layout import group_lines
from docintel.types import Line, Span

PAD = 0.3  # crop margin, in line heights (glyphs overhang the text-layer box)
GAP = 16  # white pixels between crops
STRIP_MAX_PIXELS = 12_000_000

Box = tuple[int, int, int, int]
# I2: reader noise inside a printed number, never a changed digit, so a lying text layer is
# still caught: a space after the decimal mark ("13 646, 11") and a junk mark for a thin-space
# grouper ("116~742,13").
_SPLIT_DECIMALS = re.compile(r"(\d[.,]) (\d{2})(?!\d)")
_JUNK_GROUPER = re.compile(r"(?<=\d)[~_](?=\d{3}(?!\d))")


def tidy(text: str) -> str:
    return _JUNK_GROUPER.sub(" ", _SPLIT_DECIMALS.sub(r"\1\2", text))


@dataclass(frozen=True)
class Piece:
    page_no: int
    region: Box  # in page pixels
    lines: tuple[str, ...]  # the cited line IDs this piece shows


def _height(b: Sequence[float]) -> float:
    return max(b[3] - b[1], 1.0)


def _pad(b: Sequence[float], w: int, h: int) -> Box:
    p = PAD * _height(b)
    return (
        max(0, int(b[0] - p)),
        max(0, int(b[1] - p)),
        min(w, int(b[2] + p) + 1),
        min(h, int(b[3] + p) + 1),
    )


def plan(cited: Mapping[int, Sequence[Line]], sizes: Mapping[int, tuple[int, int]]) -> list[Piece]:
    """One padded piece per cited line, in page order."""
    return [Piece(n, _pad(ln.bbox, *sizes[n]), (ln.id,)) for n in sorted(cited) for ln in cited[n]]


def _size(p: Piece) -> tuple[int, int]:
    x0, y0, x1, y1 = p.region
    return x1 - x0, y1 - y0


def batches(pieces: Sequence[Piece]) -> list[list[Piece]]:
    """Pieces in order, packed into strips of at most STRIP_MAX_PIXELS (width x height)."""
    out: list[list[Piece]] = []
    w = h = 0
    for p in pieces:
        pw, ph = _size(p)
        nw, nh = max(w, pw), h + ph + (GAP if h else 0)
        if out and nw * nh > STRIP_MAX_PIXELS:
            out.append([p])
            w, h = pw, ph
        else:
            if not out:
                out.append([])
            out[-1].append(p)
            w, h = nw, nh
    return out


def render(
    pieces: Sequence[Piece], images: Mapping[int, Image.Image]
) -> tuple[bytes, list[tuple[Piece, int]]]:
    """The strip PNG and each piece's top offset in it (pieces sit at x = 0)."""
    w = max(_size(p)[0] for p in pieces)
    h = sum(_size(p)[1] for p in pieces) + GAP * (len(pieces) - 1)
    strip = Image.new("RGB", (w, h), "white")
    placed: list[tuple[Piece, int]] = []
    y = 0
    for p in pieces:
        strip.paste(images[p.page_no].convert("RGB").crop(p.region), (0, y))
        placed.append((p, y))
        y += _size(p)[1] + GAP
    out = io.BytesIO()
    strip.save(out, "PNG")
    return out.getvalue(), placed


def _owner(piece: Piece, lines: Mapping[str, Line], x: float, y: float) -> str | None:
    """The cited line of this piece whose box holds the point (page pixels), nearest first."""
    best: tuple[float, str] | None = None
    for lid in piece.lines:
        b = lines[lid].bbox
        tol = 0.5 * _height(b)
        if b[1] - tol <= y <= b[3] + tol and b[0] - 4 * tol <= x <= b[2] + 4 * tol:
            d = abs(y - (b[1] + b[3]) / 2)
            if best is None or d < best[0]:
                best = (d, lid)
    return best[1] if best else None


def map_back(
    spans: Sequence[Span], placed: Sequence[tuple[Piece, int]], lines: Mapping[str, Line]
) -> dict[str, Line]:
    """OCR spans of a strip -> one Line per cited ID (same id and box, the text the reader saw;
    empty when it saw nothing there). Span boxes come back in page pixels."""
    got: dict[str, list[Span]] = {lid: [] for p, _ in placed for lid in p.lines}
    page_of = {lid: p.page_no for p, _ in placed for lid in p.lines}
    for sp in spans:
        cx, cy = (sp.bbox[0] + sp.bbox[2]) / 2, (sp.bbox[1] + sp.bbox[3]) / 2
        for p, top in placed:
            w, h = _size(p)
            if top <= cy < top + h and cx < w:
                dx, dy = p.region[0], p.region[1] - top
                lid = _owner(p, lines, cx + dx, cy + dy)
                if lid is not None:
                    b = sp.bbox
                    moved = (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)
                    got[lid].append(sp.model_copy(update={"bbox": moved}))
                break
    out: dict[str, Line] = {}
    for lid, sps in got.items():
        rows = group_lines(sps, page_of[lid])
        out[lid] = Line(
            id=lid,
            text=tidy(" ".join(r.text for r in rows)),
            bbox=lines[lid].bbox,
            spans=[s for r in rows for s in r.spans],
        )
    return out


async def read_visible(
    cited: Mapping[int, Sequence[Line]], images: Mapping[int, bytes]
) -> dict[str, Line]:
    """What the page images show on the cited lines (module docstring). One OCR call per strip."""
    if not cited:
        return {}
    pics = {n: Image.open(io.BytesIO(images[n])) for n in cited}
    pieces = plan(cited, {n: im.size for n, im in pics.items()})
    by_id = {ln.id: ln for ls in cited.values() for ln in ls}
    seen: dict[str, Line] = {}
    for group in batches(pieces):
        strip, placed = render(group, pics)
        async with admit("ocr"):  # B2: the same admission as page acquisition
            page = await OcrClient().read(strip, rotation=False)
        seen |= map_back(page.spans, placed, by_id)
    return seen
