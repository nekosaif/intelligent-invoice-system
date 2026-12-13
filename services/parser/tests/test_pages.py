import base64
import io
import sys
import time

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from parser_svc import app as app_mod
from parser_svc.app import create_app
from parser_svc.limits import Limits


def _pdf(draw, pages=1, size=(612, 792)) -> bytes:
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=size)
    for i in range(pages):
        draw(c, i)
        c.showPage()
    c.save()
    return b.getvalue()


def _png(w=600, h=800, color="white") -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


def _post(client, data: bytes) -> str:
    return client.post("/blobs", content=data).json()["sha256"]


def pages(client, data, start=1, end=None, **q):
    sha = _post(client, data)
    r = client.post(f"/pdf/{sha}/pages", params={"start": start, "end": end or start, **q})
    assert r.status_code == 200, r.text
    return r.json()["pages"]


def image_pages(client, data, start=1, end=None):
    sha = _post(client, data)
    r = client.post(f"/image/{sha}/pages", params={"start": start, "end": end or start})
    assert r.status_code == 200, r.text
    return r.json()["pages"]


@pytest.fixture
def pdf_with_text():
    return _pdf(lambda c, i: c.drawString(72, 700, "Invoice No: INV-1001"))


@pytest.fixture
def pdf_with_scan():
    def draw(c, i):
        c.drawImage(__import__("reportlab.lib.utils", fromlist=["ImageReader"]).ImageReader(io.BytesIO(_png(600, 800, "gray"))),
                    0, 0, 612, 792)
    return _pdf(draw)


@pytest.fixture
def pdf_with_render_mode_3_text():
    def draw(c, i):
        t = c.beginText(72, 600)
        t.setTextRenderMode(3)
        t.textLine("this text is invisible to a person")
        c.drawText(t)
    return _pdf(draw)


@pytest.fixture
def pdf_20_pages():
    return _pdf(lambda c, i: c.drawString(72, 700, f"Page {i + 1} of the invoice batch"), pages=20)


@pytest.fixture
def tiff_3_frames():
    b = io.BytesIO()
    f = [Image.new("RGB", (100, 100), c) for c in ("red", "green", "blue")]
    f[0].save(b, "TIFF", save_all=True, append_images=f[1:])
    return b.getvalue()


@pytest.fixture
def jpeg_exif_rotate_90_of_400x200():
    im, b = Image.new("RGB", (400, 200), "white"), io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW to display
    im.save(b, "JPEG", exif=exif)
    return b.getvalue()


def test_digital_pdf_uses_text_layer(client, pdf_with_text):
    p = pages(client, pdf_with_text)[0]
    assert p["needs_ocr"] is False
    span = next(s for s in p["spans"] if "INV-1001" in s["text"])
    x0, y0, x1, y1 = span["bbox"]
    assert 0 <= x0 < x1 <= p["width"] and 0 <= y0 < y1 <= p["height"]
    assert abs(x0 - 72 * 300 / 72) < 6
    assert abs((y0 + y1) / 2 - (792 - 703) * 300 / 72) < 20  # y flipped: baseline 700pt from the bottom
    assert base64.b64decode(p["png_b64"])[:4] == b"\x89PNG"
    assert abs(p["width"] - 2550) <= 1 and abs(p["height"] - 3300) <= 1  # pdfium rounds up


def test_image_only_page_needs_ocr(client, pdf_with_scan):
    p = pages(client, pdf_with_scan)[0]
    assert (p["needs_ocr"], p["reason"]) == (True, "no_text") and p["image_coverage"] > 0.95


def test_invisible_text_forces_ocr(client, pdf_with_render_mode_3_text):
    p = pages(client, pdf_with_render_mode_3_text)[0]
    assert p["hidden_text"] and p["reason"] == "hidden_text" and p["spans"] == []


def test_tiny_and_offpage_text_is_hidden(client):
    def draw(c, i):
        c.setFont("Helvetica", 2)
        c.drawString(72, 700, "tiny text that nobody can read")
    assert pages(client, _pdf(draw))[0]["hidden_text"]
    assert pages(client, _pdf(lambda c, i: c.drawString(900, 700, "off the page entirely, far right")))[0]["hidden_text"]


def test_page_ranges_are_honoured(client, pdf_20_pages):
    assert [p["page_no"] for p in pages(client, pdf_20_pages, start=9, end=16)] == list(range(9, 17))


def test_render_cap_long_side(client):
    p = pages(client, _pdf(lambda c, i: c.drawString(72, 700, "Invoice No: INV-1001"), size=(2000, 3000)))[0]
    assert max(p["width"], p["height"]) <= 3500
    assert p["spans"][0]["bbox"][2] <= p["width"]


def test_multiframe_tiff_is_three_pages(client, tiff_3_frames):
    assert len(image_pages(client, tiff_3_frames, 1, 3)) == 3


def test_multiframe_tiff_inspects_as_three_pages(client, tiff_3_frames):
    # Pillow's n_frames after a failed seek(2000) reported 2001 for any multi-page TIFF (Task 27 B2).
    r = client.post("/blobs", content=tiff_3_frames).json()
    assert (r["kind"], r["pages"]) == ("image", 3)
    assert client.post(f"/image/{r['sha256']}/pages", params={"start": 4, "end": 4}).json() == {"reason": "bad_range"}


@pytest.mark.parametrize(("frames", "pages"), [(1, 1), (3, 3), (4, None)])
def test_tiff_page_count_stops_at_the_limit(frames, pages):
    import dataclasses

    from parser_svc.image import page_count
    from parser_svc.limits import Reject

    b = io.BytesIO()
    f = [Image.new("L", (1, 1)) for _ in range(frames)]
    f[0].save(b, "TIFF", save_all=True, append_images=f[1:])
    limits = dataclasses.replace(Limits.from_env(), max_pdf_pages=3)
    with Image.open(b) as im:
        if pages is None:
            with pytest.raises(Reject, match="too_many_pages"):
                page_count(im, limits)
        else:
            assert page_count(im, limits) == pages
            assert im.tell() == 0


def test_exif_rotation_is_applied(client, jpeg_exif_rotate_90_of_400x200):
    p = image_pages(client, jpeg_exif_rotate_90_of_400x200)[0]
    assert (p["width"], p["height"]) == (600, 1200) and p["needs_ocr"]


@pytest.mark.parametrize("q", [
    {"start": 0, "end": 1}, {"start": 3, "end": 2}, {"start": 1, "end": 9}, {"start": 19, "end": 21},
    {"start": 1, "end": 1, "dpi": 71}, {"start": 1, "end": 1, "dpi": 401}, {"start": "x"},
])
def test_bad_range(client, pdf_20_pages, q):
    r = client.post(f"/pdf/{_post(client, pdf_20_pages)}/pages", params=q)
    assert r.status_code == 422 and r.json()["reason"] == "bad_range"


def test_missing_blob_is_404(client):
    assert client.post("/pdf/" + "0" * 64 + "/pages").status_code == 404


def test_hung_render_is_503_timeout_and_temp_files_are_removed(tmp_path, pdf_with_text, monkeypatch):
    monkeypatch.setattr(app_mod, "PAGES_CMD", [sys.executable, "-c", "import time; time.sleep(60)"])
    from fastapi.testclient import TestClient
    lim = Limits(**{**Limits.from_env().__dict__, "page_timeout_s": 1.0})
    with TestClient(create_app(lim, tmp_path / "blobs")) as c:
        sha = _post(c, pdf_with_text)
        t0 = time.monotonic()
        r = c.post(f"/pdf/{sha}/pages")
        assert time.monotonic() - t0 < 4
        assert r.status_code == 503 and r.json()["reason"] == "timeout"
        assert c.get("/healthz").status_code == 200
    assert not list(tmp_path.glob("pages-*")) and not list(tmp_path.glob("sheet-*"))  # scratch = cache dir's parent


def _fresh(c, data):  # pages() with the default dpi
    return pages(c, data)[0]


def test_whitespace_only_text_objects_do_not_count(client):
    def draw(c, i):
        for k in range(30):
            c.drawString(72, 700 - 12 * k, "     ")
    p = _fresh(client, _pdf(draw))
    assert (p["needs_ocr"], p["reason"], p["char_count"]) == (True, "no_text", 0)


def test_bad_char_ratio_over_non_whitespace(tmp_path, monkeypatch):
    # standard fonts cannot encode U+FFFD, so feed the analysis a crafted string: 3 bad of 50
    # non-whitespace chars (6%) plus 40 spaces, which must not dilute the ratio below 0.05
    from parser_svc import pdf as pdf_mod
    f = tmp_path / "a.pdf"
    f.write_bytes(_pdf(lambda c, i: c.drawString(72, 700, "x")))
    monkeypatch.setattr(pdf_mod, "_text_of", lambda o, tp: "A" * 47 + " " * 40 + "\ufffd" * 3)
    (tmp_path / "o").mkdir()
    [p] = pdf_mod.render_pages(f, 1, 1, 72, tmp_path / "o", Limits.from_env())
    assert 0.05 < p["bad_char_ratio"] < 0.07 and p["reason"] == "bad_chars"


def test_rotate_90_span_position(client):
    def draw(c, i):
        c.setPageRotation(90)
        c.drawString(72, 500, "Invoice No: INV-1001")  # reportlab swaps the box: 792x612 user space
    p = _fresh(client, _pdf(draw))
    # rotated 90 CW onto 612x792: rendered x = user y = 500pt, rendered y = user x = 72pt
    x0, y0, x1, y1 = p["spans"][0]["bbox"]
    k = p["width"] / 612
    assert p["height"] > p["width"] and abs(x0 - 500 * k) < 10 and abs(y0 - 72 * k) < 10 and y1 - y0 > 100  # text now runs down the page



def test_cropbox_origin_offset(client):
    def draw(c, i):
        c.setCropBox((100, 200, 500, 600))
        c.drawString(172, 500, "Invoice No: INV-1001")
    p = _fresh(client, _pdf(draw))
    x0, y0, x1, y1 = p["spans"][0]["bbox"]
    k = p["width"] / 400  # 400x400pt crop
    assert abs(x0 - 72 * k) < 6 and abs((y0 + y1) / 2 - (600 - 503) * k) < 30


def test_span_scales_with_capped_png(client):
    # 5000x4000pt page is capped to 3500 px; text at 10% from left, baseline 27.5% from top
    def draw(c, i):
        c.setFont("Helvetica", 100)
        c.drawString(500, 3000 - 100, "Invoice No: INV-1001")
    p = _fresh(client, _pdf(draw, size=(5000, 4000)))
    assert p["width"] == 3500 and p["height"] == 2800
    x0, y0, x1, y1 = p["spans"][0]["bbox"]
    assert abs(x0 / p["width"] - 0.1) < 0.003 and 0.275 <= y1 / p["height"] < 0.29  # baseline at 0.275, y1 includes descent
