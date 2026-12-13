"""PaddleOCR-VL `Spotting:` thin client against a mocked vLLM OpenAI-compatible server."""
import base64
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import draw_text, ocr
from ocr_svc.app import create_app
from ocr_svc.engines import PaddleVLEngine, Settings, spotting_to_spans

SPOT_MAX = 2048 * 28 * 28


def loc(*n: int) -> str:
    return "".join(f"<|LOC_{v}|>" for v in n)


class _VLLM(BaseHTTPRequestHandler):
    def do_POST(self):
        srv = self.server
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        srv.requests.append(req)
        url = req["messages"][0]["content"][0]["image_url"]["url"]
        srv.sizes.append(Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size)
        if srv.delay:
            time.sleep(srv.delay)
        body = json.dumps({"choices": [{"message": {"content": srv.content}, "finish_reason": srv.finish}],
                           "usage": {}}).encode()
        self.send_response(srv.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def vllm():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _VLLM)
    srv.daemon_threads = True
    srv.requests, srv.sizes, srv.delay, srv.status, srv.finish = [], [], 0.0, 200, "stop"
    srv.content = ""
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = f"http://127.0.0.1:{srv.server_port}/v1"
    yield srv
    srv.shutdown()


def test_loc_tokens_parse_to_axis_aligned_boxes_in_page_pixels():
    content = ("INVOICE 42" + loc(100, 200, 300, 210, 310, 400, 90, 390) + "\n"
               "no box here\n"
               "edge" + loc(950, 0, 1200, 0, 1200, 50, 950, 50) + "\n"  # x past the grid: clamped to the page
               "flat" + loc(10, 10, 20, 10, 20, 10, 10, 10) + "\n"  # zero height: dropped
               + loc(1, 1, 2, 1, 2, 2, 1, 2) + "\n"  # no text: dropped
               "Qty" + loc(0, 500, 50, 500, 50, 600, 0, 600) + "Amount" + loc(500, 500, 600, 500, 600, 600, 500, 600)
               + "\ntrunc" + loc(1, 2, 3, 4))  # fewer than 8 tokens (cut off): dropped
    spans = spotting_to_spans(content, 2000, 1000)
    assert [s.text for s in spans] == ["INVOICE 42", "edge", "Qty", "Amount"]  # two items on one line: two spans
    assert spans[3].bbox == (1000.0, 500.0, 1200.0, 600.0)
    assert spans[0].bbox == (180.0, 200.0, 620.0, 400.0)
    assert spans[1].bbox == (1900.0, 0.0, 2000.0, 50.0)
    assert all(s.conf == 0.9 for s in spans)  # R15: synthetic


def test_malformed_loc_runs_do_not_leak_into_text():
    box = loc(1, 1, 9, 1, 9, 9, 1, 9)
    assert [s.text for s in spotting_to_spans("A" + loc(1, 2, 3, 4) + "B" + box, 1000, 1000)] == ["B"]  # truncated run
    for extra in (loc(5), loc(5, 6)):  # 9 or 10 tokens before the next item
        assert [s.text for s in spotting_to_spans("A" + box + extra + "B" + box, 1000, 1000)] == ["A", "B"]


def test_text_without_locations_falls_back_to_rapidocr(vllm, rapid):
    vllm.content = "TOTAL 123.45\nsome text, no LOC tokens"  # finish_reason "stop", but nothing located
    page = ocr(vl_app(vllm, rapid), draw_text("TOTAL 123.45"))
    assert page["engine"] == "rapidocr" and "123.45" in " ".join(s["text"] for s in page["spans"])


def test_small_page_is_upscaled_and_boxes_map_back(vllm):
    vllm.content = "TOTAL 9.99" + loc(100, 200, 300, 200, 300, 400, 100, 400)
    spans, frame = PaddleVLEngine(vllm.url).read(Image.new("RGB", (500, 250), "white"))
    assert vllm.sizes == [(1000, 500)]  # long side < 1500: x2
    assert frame is None and [(s.text, s.bbox) for s in spans] == [("TOTAL 9.99", (50.0, 50.0, 150.0, 100.0))]


def test_large_page_is_capped_and_boxes_map_back(vllm):
    vllm.content = "x" + loc(500, 500, 1000, 500, 1000, 1000, 500, 1000)
    spans, _ = PaddleVLEngine(vllm.url).read(Image.new("RGB", (2000, 1500), "white"))
    (w, h), = vllm.sizes
    assert w * h <= SPOT_MAX and abs(w / h - 2000 / 1500) < 0.01  # not upscaled, shrunk under the pixel cap
    assert spans[0].bbox == (1000.0, 750.0, 2000.0, 1500.0)  # in the ORIGINAL PNG's pixels


def test_upscale_is_capped_too(vllm):
    PaddleVLEngine(vllm.url).read(Image.new("RGB", (1400, 1000), "white"))
    (w, h), = vllm.sizes
    assert w * h <= SPOT_MAX and w > 1400  # x2 would be 2.8 MP; the cap wins, still larger than the input


def test_request_shape(vllm):
    vllm.content = ""
    PaddleVLEngine(vllm.url, model="PaddleOCR-VL-1.8-0.9B").read(Image.new("RGB", (100, 50), "white"))
    req, = vllm.requests
    assert req["model"] == "PaddleOCR-VL-1.8-0.9B" and req["temperature"] == 0 and req["max_tokens"] > 0
    parts = req["messages"][0]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,") and parts[1] == {"type": "text", "text": "Spotting:"}
    assert "mm_processor_kwargs" not in json.dumps(req)  # vLLM 0.35 rejects per-request mm kwargs (400)


def vl_app(vllm, rapid, **kw):
    return TestClient(create_app(Settings(OCR_ENGINE="paddleocr_vl", VLLM_OCR_URL=vllm.url, **kw), fallback=rapid))


def test_vl_engine_serves_spans(vllm, rapid):
    vllm.content = "TOTAL 123.45" + loc(100, 200, 300, 200, 300, 400, 100, 400)
    c = vl_app(vllm, rapid)
    assert c.get("/healthz").json() == {"engine": "paddleocr_vl"}
    page = ocr(c, draw_text("TOTAL 123.45"))
    assert page["engine"] == "paddleocr_vl" and [s["text"] for s in page["spans"]] == ["TOTAL 123.45"]
    assert page["quality"]["mean_conf"] == 0.9


def test_length_stop_falls_back_to_rapidocr(vllm, rapid):
    vllm.content, vllm.finish = "FUNG® " * 50 + loc(1, 1, 9, 1, 9, 9, 1, 9), "length"
    page = ocr(vl_app(vllm, rapid), draw_text("TOTAL 123.45"))
    assert page["engine"] == "rapidocr" and "123.45" in " ".join(s["text"] for s in page["spans"])


def test_timeout_falls_back_to_rapidocr(vllm, rapid):
    vllm.delay = 2.0
    t = time.perf_counter()
    page = ocr(vl_app(vllm, rapid, VLLM_OCR_TIMEOUT_S=0.3), draw_text("TOTAL 123.45"))
    assert page["engine"] == "rapidocr" and "123.45" in " ".join(s["text"] for s in page["spans"])
    assert time.perf_counter() - t < 2.0


def test_http_error_and_unreachable_fall_back(vllm, rapid):
    vllm.status = 500
    assert ocr(vl_app(vllm, rapid), draw_text("TOTAL 1"))["engine"] == "rapidocr"
    dead = TestClient(create_app(Settings(OCR_ENGINE="paddleocr_vl", VLLM_OCR_URL="http://127.0.0.1:1/v1"), fallback=rapid))
    assert ocr(dead, draw_text("TOTAL 1"))["engine"] == "rapidocr"


@pytest.mark.gpu
def test_vl_engine_reads_invoice_on_real_server(vl_client, sample_invoice_png):
    """Needs vllm-ocr serving PaddleOCR-VL-1.8 (VLLM_OCR_URL, default http://localhost:8118/v1)."""
    page = ocr(vl_client, sample_invoice_png)
    assert page["engine"] == "paddleocr_vl"  # not the RapidOCR fallback
    text = " ".join(s["text"] for s in page["spans"])
    assert "INV-2042" in text and "54.73" in text and len(page["spans"]) > 10  # line-level: one span per line/cell
    assert all(0 <= s["bbox"][0] < s["bbox"][2] <= page["width"] and 0 <= s["bbox"][1] < s["bbox"][3] <= page["height"]
               for s in page["spans"])
