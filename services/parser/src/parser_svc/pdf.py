"""PDF page rendering and text-layer extraction. Runs only inside pages_child (killable process).

Spans are text objects (one per show-text operation) in PNG pixels, origin top-left.

Visible-text rule (spec §6), a best-effort filter (contracts §7: the guarantee is the core's OCR re-check of
grounded values). A text object is hidden, which drops it and sends the page to OCR, when:
- geometry (page space, through every enclosing Form XObject matrix): render mode paints nothing (3, 7),
  effective font size under MIN_FONT_PT, off the page, or squashed (horizontal font size under MIN_WIDTH_PT,
  or for 2+ characters a baseline under MIN_ADVANCE_EM of it per character: glyphs stacked by Tc < 0); or
- pixels, from two extra renders at LOW_DPI, one normal and one with every text object set invisible
  (the text-free background; pdfium honours the mode for text inside Form XObjects too):
  (i) the colour it paints (fill and/or stroke per render mode, weighted by its alpha) is within MIN_INK of
      the median of the text-free render in its box (white-on-white, alpha 0, white text over a rule or
      over other text, navy on a striped navy band), or
  (ii) the normal and text-free renders are identical in its box, within MIN_DIFF (covered by a shape or
      image, clipped away, hidden optional content).
Known residuals: a hidden object whose box also holds visible ink from another text object (a decoy drawn
over a cover), a paint colour that cannot be read (pattern fills: only (ii) applies), partial covers and
partial clipping, and glyphs whose shapes disagree with their ToUnicode text (the probe test).
"""
import ctypes
import math
import unicodedata
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import ImageChops, ImageStat

from .limits import Limits, Reject

MAX_SIDE_PX = 3500
MIN_FONT_PT = 4.0
MIN_WIDTH_PT = 1.0  # horizontal font size (font size x horizontal scale through every matrix and Tz)
MIN_ADVANCE_EM = 0.08  # glyph-tight baseline per character, 2+ chars; real text is 0.13 em or more ("''")
MIN_INK = 16  # paint colour within this of the background median (max over RGB, 0-255): not legible
MIN_DIFF = MIN_INK  # normal vs text-free render within this in the box: nothing legible drawn (alpha 0.96 cover)
LOW_DPI = 100  # the two extra renders; at most the main render's scale
MIN_BOX_PX = 3  # smaller boxes are widened so a hairline glyph is compared with the paper beside it
MAX_SPANS = 20_000  # per page manifest; extra spans are dropped and truncated_spans is set


def open_pdf(path: Path) -> pdfium.PdfDocument:
    """A PDF needing a user password is rejected (encrypted). One with only an owner (permissions) password
    opens without one and is accepted (ruling R31): see permissions_encrypted()."""
    try:
        return pdfium.PdfDocument(path)
    except pdfium.PdfiumError as e:
        raise Reject("encrypted" if e.err_code == pdfium_c.FPDF_ERR_PASSWORD else "corrupt") from None


def permissions_encrypted(pdf: pdfium.PdfDocument) -> bool:
    return pdfium_c.FPDF_GetSecurityHandlerRevision(pdf.raw) != -1


def _text_of(obj, textpage) -> str:
    n = pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, None, 0)  # bytes, UTF-16LE with terminator
    buf = ctypes.create_string_buffer(n)
    pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), n)
    return buf.raw.decode("utf-16-le", "replace").rstrip("\x00")


def _to_page(rot: int, box: tuple[float, float, float, float]):
    """User-space point -> rendered points (origin top-left), honouring /Rotate and the crop box."""
    cx0, cy0, cx1, cy1 = box
    w0, h0 = cx1 - cx0, cy1 - cy0

    def f(x: float, y: float) -> tuple[float, float]:
        u, v = x - cx0, y - cy0
        return {0: (u, h0 - v), 90: (v, u), 180: (w0 - u, v), 270: (h0 - v, w0 - u)}[rot]

    return f


def _page_space(o, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Objects inside Form XObjects report form-space geometry: apply every enclosing form's matrix."""
    k = o.container
    while k is not None:
        m = k.get_matrix()
        pts = [m.on_point(*p) for p in pts]
        k = k.container
    return pts


def _quad(o) -> list[tuple[float, float]]:
    """Corners in page space; for text, quad[0] -> quad[1] runs along the baseline."""
    try:
        q = list(o.get_quad_points())
    except pdfium.PdfiumError:
        l, b, r, t = o.get_bounds()
        q = [(l, b), (r, b), (r, t), (l, t)]
    return _page_space(o, q)


def _bounds(f, pts) -> tuple[float, float, float, float]:
    pts = [f(*p) for p in pts]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _crop(img, box):
    """`box` (pixels) widened to at least MIN_BOX_PX around its centre and clipped to the image; None if empty."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    hw, hh = max(box[2] - box[0], MIN_BOX_PX) / 2, max(box[3] - box[1], MIN_BOX_PX) / 2
    x0, y0 = max(math.floor(cx - hw), 0), max(math.floor(cy - hh), 0)
    x1, y1 = min(math.ceil(cx + hw), img.width), min(math.ceil(cy + hh), img.height)
    return img.crop((x0, y0, x1, y1)) if x1 > x0 and y1 > y0 else None


_FILL_MODES, _STROKE_MODES = (0, 2, 4, 6), (1, 2, 5, 6)


def _paints(o, mode: int) -> list[tuple[int, int, int, int]] | None:
    """RGBA of what the object paints (fill and/or stroke); None if a colour cannot be read (patterns)."""
    out = []
    for modes, get in ((_FILL_MODES, pdfium_c.FPDFPageObj_GetFillColor), (_STROKE_MODES, pdfium_c.FPDFPageObj_GetStrokeColor)):
        if mode in modes:
            c = [ctypes.c_uint() for _ in range(4)]
            if not get(o.raw, *c):
                return None
            out.append(tuple(v.value for v in c))
    return out


def _visible(rec, lo, bg) -> bool:
    """Pixel half of the rule; rec["box"] in low-res pixels, lo/bg = normal and text-free LOW_DPI renders."""
    a, b = _crop(lo, rec["box"]), _crop(bg, rec["box"])
    if a is None:
        return False
    if max(hi for _, hi in ImageChops.difference(a, b).getextrema()) < MIN_DIFF:  # (ii) draws nothing
        return False
    if rec["paints"] is None:
        return True
    med = ImageStat.Stat(b).median
    return any(al / 255 * max(abs(c - m) for c, m in zip((r, g, bl), med)) >= MIN_INK  # (i) contrast
               for r, g, bl, al in rec["paints"])


def _bad(c: str) -> bool:
    return c == "\ufffd" or "\ue000" <= c <= "\uf8ff" or (unicodedata.category(c) == "Cc" and not c.isspace())


def _analyse(page, w: float, h: float, sx: float, sy: float, lo_scale: float) -> dict:
    """Geometry first, while the page is intact; then every text object is made invisible for the
    text-free render. Call this after the PNG is rendered: it changes the page."""
    f = _to_page(page.get_rotation() % 360, page.get_cropbox())
    lo = page.render(scale=lo_scale).to_pil().convert("RGB")
    tp = page.get_textpage()
    recs, chars, nonws, bad, hidden, img_area = [], 0, 0, 0, False, 0.0
    try:
        for o in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT, pdfium_c.FPDF_PAGEOBJ_IMAGE]):
            if o.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                x0, y0, x1, y1 = _bounds(f, _quad(o))
                if x1 > 0 and y1 > 0 and x0 < w and y0 < h:
                    img_area += (min(x1, w) - max(x0, 0)) * (min(y1, h) - max(y0, 0))  # sum of boxes, capped below
                continue
            text = _text_of(o, tp)
            body = [c for c in text if not c.isspace()]
            chars += len(text.strip())  # blank objects count 0; "Invoice No: INV-1001" strips to exactly 20
            nonws += len(body)
            bad += sum(map(_bad, body))
            if not body:
                continue
            q = _quad(o)
            x0, y0, x1, y1 = _bounds(f, q)
            inside = x1 > 0 and y1 > 0 and x0 < w and y0 < h
            box = [max(x0, 0) * sx, max(y0, 0) * sy, min(x1, w) * sx, min(y1, h) * sy]
            fs = ctypes.c_float()
            pdfium_c.FPDFTextObj_GetFontSize(o.raw, fs)
            m = o.get_matrix()
            o0, ox, oy = _page_space(o, [m.on_point(0, 0), m.on_point(fs.value, 0), m.on_point(0, fs.value)])
            size, width, n = math.dist(o0, oy), math.dist(o0, ox), len(text.strip())
            squashed = width < MIN_WIDTH_PT or (n > 1 and math.dist(q[0], q[1]) < MIN_ADVANCE_EM * width * n)
            mode = pdfium_c.FPDFTextObj_GetTextRenderMode(o.raw)
            paints = _paints(o, mode)
            if paints == [] or size < MIN_FONT_PT or not inside or squashed:
                hidden = True
            else:
                k = lo_scale / sx  # main-render pixels -> low-res pixels
                recs.append({"text": text.strip(), "bbox": box, "box": [v * k for v in box], "paints": paints})
        for o in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT]):  # text-free: clipping modes keep clipping
            mode = pdfium_c.FPDFTextObj_GetTextRenderMode(o.raw)
            pdfium_c.FPDFTextObj_SetTextRenderMode(o.raw, pdfium_c.FPDF_TEXTRENDERMODE_CLIP if mode >= 4
                                                   else pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE)
    finally:
        tp.close()
    bg = page.render(scale=lo_scale).to_pil().convert("RGB")
    spans = []
    for r in recs:
        if not _visible(r, lo, bg):
            hidden = True
        else:
            spans.append({"text": r["text"], "bbox": r["bbox"], "conf": 1.0})
    truncated = len(spans) > MAX_SPANS
    spans = spans[:MAX_SPANS]
    return {"spans": spans, "char_count": chars, "bad_char_ratio": bad / nonws if nonws else 0.0,
            "hidden_text": hidden, "image_coverage": min(1.0, img_area / (w * h)) if w * h else 0.0,
            "truncated_spans": truncated}


def needs_ocr(char_count: int, bad_ratio: float, hidden: bool, coverage: float) -> str | None:
    if char_count < 20:
        return "no_text"
    if bad_ratio > 0.05:
        return "bad_chars"
    if hidden:
        return "hidden_text"
    if coverage > 0.85 and char_count < 200:
        return "image_page"
    return None


def render_pages(path: Path, start: int, end: int, dpi: int, out: Path, limits: Limits) -> list[dict]:
    pdf = open_pdf(path)
    try:
        if end > len(pdf):
            raise Reject("bad_range")
        result = []
        for no in range(start, end + 1):
            page = pdf[no - 1]  # one page at a time
            try:
                w, h = page.get_size()
                scale = min(dpi / 72, MAX_SIDE_PX / max(w, h))
                img = page.render(scale=scale).to_pil().convert("RGB")
                img.info.clear()  # no metadata in the PNG
                img.save(out / f"{no}.png", "PNG")
                info = _analyse(page, w, h, img.width / w, img.height / h, min(LOW_DPI / 72, scale))
            finally:
                page.close()
            reason = needs_ocr(info["char_count"], info["bad_char_ratio"], info["hidden_text"], info["image_coverage"])
            result.append({"page_no": no, "width": img.width, "height": img.height, **info,
                           "needs_ocr": reason is not None, "reason": reason})
        return result
    except pdfium.PdfiumError:
        raise Reject("corrupt") from None
    finally:
        pdf.close()
