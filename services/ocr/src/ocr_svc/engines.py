"""Reader engines. No binarization, thresholding or sharpening anywhere: modern readers do worse with it.

Default (ruling R32): RapidOcrEngine, PP-OCRv6 on CPU, real per-line confidences.
Opt-in: PaddleVLEngine, a thin client for PaddleOCR-VL-1.8's `Spotting:` prompt on plain vLLM. Its `conf` is
SYNTHETIC (a constant 0.9, ruling R15 kept: calibration is fitted on RapidOCR confidences). Do not treat it as a
measured probability.
"""
import base64
import io
import re
import threading
from typing import Literal, Protocol

import cv2
import httpx
import numpy as np
from PIL import Image
from pydantic import BaseModel
from pydantic_settings import BaseSettings

BBox = tuple[float, float, float, float]  # x0,y0,x1,y1 in pixels of the page PNG, origin top-left


class Span(BaseModel):
    text: str
    bbox: BBox
    conf: float


class Settings(BaseSettings):
    OCR_ENGINE: Literal["rapidocr", "paddleocr_vl"] = "rapidocr"  # anything else fails startup
    VLLM_OCR_URL: str = "http://vllm-ocr:8000/v1"
    VLLM_OCR_MODEL: str = "PaddleOCR-VL-1.8-0.9B"
    # One Spotting call; a timeout falls back to RapidOCR (up to 4 reads, ~4.3 s each), all inside the core's 180 s.
    VLLM_OCR_TIMEOUT_S: float = 30.0
    MAX_BODY_BYTES: int = 50 * 1024 * 1024
    MAX_PIXELS: int = 16_000_000  # the parser never emits more than 3500 x 3500 (12.25 MP)


class Engine(Protocol):
    name: str
    line_level: bool  # True: one span per text line (box shape says something about text direction)

    def read(self, img: Image.Image) -> tuple[list[Span], Image.Image | None]:
        """Spans plus the image their boxes refer to (None: the input image itself)."""
        ...


class RapidOcrEngine:
    """PP-OCRv6 (det small + rec small, ONNX Runtime, CPU) via RapidOCR >= 3.9.0; weights are inside the wheel."""

    name = "rapidocr"
    line_level = True

    def __init__(self) -> None:
        from rapidocr import RapidOCR

        # Thread caps (trust-boundary review C1): ORT defaults to one thread per host core per session. With these:
        # 4.3 s per A4 read; threads per worker as measured in the container are in the Dockerfile comment.
        cv2.setNumThreads(2)
        self._ocr = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                                     "EngineConfig.onnxruntime.inter_op_num_threads": 1})
        self._lock = threading.Lock()  # one ONNX session; serialise calls

    def read(self, img: Image.Image) -> tuple[list[Span], Image.Image | None]:
        # use_cls=False: the 180-degree line classifier would silently flip upside-down text and hide a wrong page
        # orientation; with it off an upside-down page reads at low confidence, which fix_rotation can see.
        with self._lock:
            out = self._ocr(np.asarray(img.convert("RGB")), use_cls=False)
        if out.boxes is None or out.txts is None:
            return [], None
        spans = []
        for quad, text, conf in zip(out.boxes, out.txts, out.scores):
            xs, ys = [p[0] for p in quad], [p[1] for p in quad]
            x0, y0 = max(0.0, min(xs)), max(0.0, min(ys))
            x1, y1 = min(float(img.width), max(xs)), min(float(img.height), max(ys))
            if text.strip() and x1 > x0 and y1 > y0:
                spans.append(Span(text=text, bbox=(x0, y0, x1, y1), conf=float(conf)))
        return spans, None


VL_CONF = 0.9  # R15: synthetic. vLLM can return logprobs (task 8b), but calibration is fitted on RapidOCR confidences
SPOT_MAX_PIXELS = 2048 * 28 * 28  # model card's Spotting cap; also set server-side (--mm-processor-kwargs max_pixels)
# Task 8b: largest non-looping page used 816 completion tokens; repetition loops ran to the context end (~6.2k tokens,
# ~9 s). The cap ends a loop at ~3 s, then finish_reason "length" sends the page to RapidOCR.
VL_MAX_TOKENS = 2048
_LOC = re.compile(r"<\|LOC_(\d+)\|>")
# One located item: text (no LOC token inside, no newline), then 4 (x, y) points. Text starts at a line start or right
# after a LOC token, so a malformed run (fewer or more than 8 tokens) never leaks token fragments into the next text.
# Usually one item per output line; a line holding two items parses as two.
_ITEM = re.compile(r"(?:^|(?<=\|>))((?:(?!<\|LOC_).)*?)((?:<\|LOC_\d+\|>){8})", re.M)


class ReaderFailed(Exception):
    """The VL reader's answer is unusable for this page (e.g. finish_reason "length"); the page goes to RapidOCR."""


def spotting_to_spans(content: str, w: int, h: int) -> list[Span]:
    """Spotting output -> one Span per located line. LOC values are on a 0-1000 grid relative to the image the model
    saw; every resize is uniform, so n / 1000 * (w, h) of the ORIGINAL page undoes it. Box = axis-aligned hull of the
    4 points, clamped to the page; text without location tokens and degenerate boxes are dropped."""
    spans = []
    for m in _ITEM.finditer(content):
        n = [int(v) for v in _LOC.findall(m.group(2))]
        xs = [min(max(v / 1000 * w, 0.0), float(w)) for v in n[0::2]]
        ys = [min(max(v / 1000 * h, 0.0), float(h)) for v in n[1::2]]
        text = m.group(1).strip()
        if text and max(xs) > min(xs) and max(ys) > min(ys):
            spans.append(Span(text=text, bbox=(min(xs), min(ys), max(xs), max(ys)), conf=VL_CONF))
    return spans


def spotting_input(img: Image.Image) -> Image.Image:
    """Model card rule: x2 when the long side is under 1500 px, never more than SPOT_MAX_PIXELS (one LANCZOS resize)."""
    w, h = img.size
    f = min(2.0 if max(w, h) < 1500 else 1.0, (SPOT_MAX_PIXELS / (w * h)) ** 0.5)
    if f == 1.0:
        return img
    return img.resize((max(1, int(w * f)), max(1, int(h * f))), Image.Resampling.LANCZOS)


class PaddleVLEngine:
    """PaddleOCR-VL-1.8 `Spotting:` over vLLM's OpenAI-compatible API (request shape as measured in task 8b,
    scripts/probes/reader_compare.py). Raises on HTTP errors, timeouts and length stops; the app then reads the page
    with RapidOCR."""

    name = "paddleocr_vl"
    line_level = True

    def __init__(self, url: str, model: str = "PaddleOCR-VL-1.8-0.9B", timeout: float = 30.0) -> None:
        self._url, self._model = f"{url.rstrip('/')}/chat/completions", model
        self._http = httpx.Client(timeout=timeout)  # thread-safe; vLLM batches concurrent pages

    def read(self, img: Image.Image) -> tuple[list[Span], Image.Image | None]:
        buf = io.BytesIO()
        spotting_input(img).convert("RGB").save(buf, "PNG")
        req = {"model": self._model, "temperature": 0, "max_tokens": VL_MAX_TOKENS,
               "messages": [{"role": "user", "content": [
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}},
                   {"type": "text", "text": "Spotting:"}]}]}
        choice = self._http.post(self._url, json=req).raise_for_status().json()["choices"][0]
        if choice["finish_reason"] == "length":
            raise ReaderFailed("length")
        content = choice["message"]["content"] or ""
        spans = spotting_to_spans(content, img.width, img.height)
        if not spans and content.strip():  # text but nothing located: never report 0 spans as a paddleocr_vl read
            raise ReaderFailed("empty")
        return spans, None
