import asyncio
import io
import json
import logging

import cv2
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageFilter
from pydantic import ValidationError

from conftest import draw_text, ocr, png
from ocr_svc import app as app_mod
from ocr_svc.app import create_app
from ocr_svc.engines import RapidOcrEngine, Settings, Span
from ocr_svc.preprocess import fix_rotation, quality


def test_reads_printed_total(client):
    page = ocr(client, draw_text("TOTAL 123.45", size=48))
    assert "123.45" in " ".join(s["text"] for s in page["spans"])
    assert page["quality"]["mean_conf"] > 0.8 and page["rotation_applied"] == 0 and page["png_b64"] is None


def test_recovers_sideways_page(client):
    page = ocr(client, draw_text("INVOICE INV-1001", size=48).rotate(90, expand=True))
    assert page["rotation_applied"] == 270 and page["png_b64"] is not None  # 90 CCW input -> 270 CCW restores it
    assert "INV-1001" in " ".join(s["text"] for s in page["spans"])


def test_recovers_upside_down_page(client):
    page = ocr(client, draw_text("INVOICE INV-1001", size=48).rotate(180))
    assert page["rotation_applied"] == 180 and page["png_b64"] is not None
    assert "INV-1001" in " ".join(s["text"] for s in page["spans"])


def _degraded_upright() -> Image.Image:
    import numpy as np
    from PIL import ImageDraw, ImageFont

    im = Image.new("RGB", (900, 200), "white")
    d = ImageDraw.Draw(im)
    for i, line in enumerate(["Widget A 2 x 10.00 = 20.00", "Cable 1 x 7.25 = 7.25", "TOTAL 54.73"]):
        d.text((20, 20 + i * 50), line, fill=(150,) * 3, font=ImageFont.load_default(size=12))
    a = np.asarray(im.filter(ImageFilter.GaussianBlur(0.8))).astype(float)
    a += np.random.default_rng(1).normal(0, 30, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype("uint8"))


def test_poor_upright_scan_is_not_rotated(client, rapid):
    img = _degraded_upright()
    spans, _ = rapid.read(img)
    assert 0.5 < quality(img, spans)["mean_conf"] < 0.8  # precondition: poor but upright; measured 0.72
    page = ocr(client, img)
    assert page["rotation_applied"] == 0 and page["png_b64"] is None


def test_blur_is_measured(client):
    sharp = ocr(client, draw_text("TOTAL 123.45", size=48))["quality"]["blur"]
    soft = ocr(client, draw_text("TOTAL 123.45", size=48).filter(ImageFilter.GaussianBlur(6)))["quality"]["blur"]
    assert soft < sharp / 4


def test_boxes_inside_page(client):
    page = ocr(client, draw_text("A B C", size=48))
    assert page["spans"]
    assert all(0 <= s["bbox"][0] < s["bbox"][2] <= page["width"] for s in page["spans"])
    assert all(0 <= s["bbox"][1] < s["bbox"][3] <= page["height"] for s in page["spans"])


def test_rotated_page_boxes_are_in_returned_png_frame(client):
    page = ocr(client, draw_text("INVOICE INV-1001", size=48).rotate(90, expand=True))
    import base64

    w, h = Image.open(io.BytesIO(base64.b64decode(page["png_b64"]))).size
    assert (w, h) == (page["width"], page["height"])
    assert all(s["bbox"][2] <= w and s["bbox"][3] <= h for s in page["spans"])


def test_rejects_non_png_and_oversize(client):
    jpg = io.BytesIO()
    draw_text("X").save(jpg, "JPEG")
    assert client.post("/ocr", content=jpg.getvalue()).status_code == 422
    assert client.post("/ocr", content=b"not an image").status_code == 422
    assert client.post("/ocr", content=jpg.getvalue()).json() == {"reason": "not_a_png"}


def test_caps_return_reason_bodies(rapid):
    small = TestClient(create_app(Settings(OCR_ENGINE="rapidocr", MAX_BODY_BYTES=100), fallback=rapid))
    r = small.post("/ocr", content=png(draw_text("X")))
    assert r.status_code == 413 and r.json() == {"reason": "too_large"}
    px = TestClient(create_app(Settings(OCR_ENGINE="rapidocr", MAX_PIXELS=1000), fallback=rapid))
    r = px.post("/ocr", content=png(draw_text("X")))
    assert r.status_code == 422 and r.json() == {"reason": "too_many_pixels"}


def test_default_pixel_cap_is_16_mp():
    assert Settings().MAX_PIXELS == 16_000_000  # parser never emits more than 3500 x 3500 = 12.25 MP


def test_router_errors_are_reason_bodies(client):
    r = client.get("/nope")
    assert r.status_code == 404 and r.json() == {"reason": "not_found"}
    r = client.get("/ocr")
    assert r.status_code == 405 and r.json() == {"reason": "method_not_allowed"}


def test_healthz(client):
    assert client.get("/healthz").json() == {"engine": "rapidocr"}


def test_quality_empty_page_has_zero_conf():
    q = quality(Image.new("RGB", (50, 50), "white"), [])
    assert q["mean_conf"] == 0.0 and q["blur"] == 0.0


def test_fix_rotation_keeps_upright_page(rapid):
    img, angle, spans = fix_rotation(draw_text("TOTAL 123.45"), rapid)
    assert angle == 0 and spans


class _FakeVL:
    name, line_level = "paddleocr_vl", False

    def __init__(self, frame):
        self.frame = frame

    def read(self, img):
        return [Span(text="TALL BLOCK", bbox=(1, 1, 20, 90), conf=0.9)], self.frame


def test_block_level_engine_tall_boxes_do_not_trigger_rotation():
    img = draw_text("X")
    out, angle, _ = fix_rotation(img, _FakeVL(None))
    assert angle == 0 and out is img


def test_engine_supplied_frame_is_returned_with_png(rapid):
    frame = Image.new("RGB", (60, 100), "white")
    c = TestClient(create_app(Settings(OCR_ENGINE="rapidocr"), engine=_FakeVL(frame), fallback=rapid))
    page = ocr(c, draw_text("X"))
    assert (page["width"], page["height"]) == (60, 100) and page["png_b64"] and page["rotation_applied"] == 0


# ---- Task 8c ----

def test_engine_default_is_rapidocr_and_auto_is_rejected():
    assert Settings().OCR_ENGINE == "rapidocr"
    for bad in ("auto", "tesseract"):
        with pytest.raises(ValidationError):
            Settings(OCR_ENGINE=bad)


def test_rapidocr_threads_are_capped(rapid):
    rapid.read(draw_text("TOTAL 123.45"))  # sessions load lazily on first use
    for sess in (rapid._ocr.text_det.session.session, rapid._ocr.text_rec.session.session):
        o = sess.get_session_options()
        assert (o.intra_op_num_threads, o.inter_op_num_threads) == (2, 1)
    assert cv2.getNumThreads() == 2


def test_rotation_off_skips_the_retry(client):
    page = client.post("/ocr?rotation=off", content=png(draw_text("INVOICE INV-1001", size=48).rotate(90, expand=True))).json()
    assert page["rotation_applied"] == 0 and page["png_b64"] is None and page["spans"]


def test_rotation_off_reads_once():
    class Counting:
        name, line_level, calls = "rapidocr", True, 0

        def read(self, img):
            Counting.calls += 1
            return [], None  # mean_conf 0 would trigger 3 retries with rotation on

    eng = Counting()
    fix_rotation(draw_text("X"), eng, rotate=False)
    assert Counting.calls == 1
    fix_rotation(draw_text("X"), eng)
    assert Counting.calls == 5


def test_bad_rotation_value_is_reason_422(client):
    r = client.post("/ocr?rotation=sideways", content=png(draw_text("X")))
    assert r.status_code == 422 and r.json() == {"reason": "bad_request"}


class _Boom:
    line_level = True

    def __init__(self, name):
        self.name = name

    def read(self, img):
        raise RuntimeError("SECRET DOCUMENT TEXT")


class _FakeRapid:
    name, line_level = "rapidocr", True

    def read(self, img):
        return [Span(text="TOTAL 1.00", bbox=(1, 1, 50, 10), conf=0.99)], None


def test_gpu_engine_failure_falls_back_to_rapidocr(caplog):
    c = TestClient(create_app(Settings(OCR_ENGINE="rapidocr"), engine=_Boom("paddleocr_vl"), fallback=_FakeRapid()))
    with caplog.at_level(logging.INFO, logger="ocr"):
        page = ocr(c, draw_text("X"))
    assert page["engine"] == "rapidocr" and page["spans"][0]["text"] == "TOTAL 1.00"
    assert "RuntimeError" in caplog.text and "SECRET" not in caplog.text


def test_engine_exception_is_503_busy_without_traceback(caplog):
    boom = _Boom("rapidocr")
    c = TestClient(create_app(Settings(OCR_ENGINE="rapidocr"), engine=boom, fallback=boom), raise_server_exceptions=False)
    with caplog.at_level(logging.INFO):
        r = c.post("/ocr", content=png(draw_text("X")))
    assert r.status_code == 503 and r.json() == {"reason": "busy"}
    assert "RuntimeError" in caplog.text and "SECRET" not in caplog.text and "Traceback" not in caplog.text
    assert all(rec.exc_info is None for rec in caplog.records)


def test_uvicorn_concurrency_limit_answers_reason_busy(client):
    """uvicorn --limit-concurrency answers with its own text/plain 503; create_app swaps in a {reason} body."""
    from uvicorn.protocols.http import h11_impl  # the image runs plain uvicorn: h11 (httptools is not installed)

    assert h11_impl.service_unavailable is app_mod.busy_503
    sent = []

    async def send(msg):
        sent.append(msg)

    asyncio.run(app_mod.busy_503({"type": "http"}, None, send))
    start, body = sent
    headers = dict(start["headers"])
    assert start["status"] == 503 and headers[b"content-type"] == b"application/json"
    assert json.loads(body["body"]) == {"reason": "busy"} and int(headers[b"content-length"]) == len(body["body"])
