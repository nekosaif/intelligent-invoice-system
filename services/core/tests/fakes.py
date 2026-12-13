"""In-process fakes for the pipeline's external dependencies."""

import asyncio
import base64
import hashlib
from collections.abc import Sequence
from decimal import Decimal

import httpx2
from pydantic import BaseModel

from docintel.ai.provider import LLMResult, Stage


class FakeLLM:
    """LLMProvider that returns scripted results per stage and records every call.

    `responses[stage]` is a model instance, an exception to raise, or a list of those
    consumed one per call (the last entry repeats).
    """

    name = "fake"

    def __init__(
        self,
        responses: dict[str, BaseModel | Exception | list[BaseModel | Exception]],
        delay: float = 0.0,  # seconds each call sleeps, so tests can observe overlap
    ) -> None:
        self.responses = responses
        self.delay = delay
        self.active = 0
        self.peak = 0  # highest number of calls in flight at once
        self.calls: list[dict[str, object]] = []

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
        self.calls.append(
            {
                "stage": stage,
                "system": system,
                "text": text,
                "images": list(images),
                "schema": schema,
                "expected_items": expected_items,
            }
        )
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
        finally:
            self.active -= 1
        script = self.responses[stage]
        item = (
            (script.pop(0) if len(script) > 1 else script[0])
            if isinstance(script, list)
            else script
        )
        if isinstance(item, Exception):
            raise item
        if not isinstance(item, schema):  # a misconfigured test, not a model failure
            raise TypeError(
                f"FakeLLM[{stage}] holds {type(item).__name__}, wanted {schema.__name__}"
            )
        return LLMResult[T](
            parsed=item,
            model="fake",
            input_tokens=len(text) // 4,
            output_tokens=10,
            cache_read_tokens=0,
            latency_ms=0,
            cost_usd=Decimal(0),
        )


# --- parser and OCR service fakes (httpx MockTransport handlers) -------------------------------

FAKE_PNG = b"\x89PNG\r\n\x1a\nfake-page"
ROTATED_PNG = b"\x89PNG\r\n\x1a\nrotated-page"


def _json(status: int, body: object) -> httpx2.Response:
    return httpx2.Response(status, json=body)


class FakeParser:
    """The parser contract (contracts §3) for `pages` pages of `kind`.

    `scanned` pages carry needs_ocr (their text-layer spans must be discarded); `reject` makes
    POST /blobs answer 422 {reason}; a page range containing a `crash_pages` page answers 422
    corrupt, one containing a `timeout_pages` page 503 timeout (as the real parser does: the
    whole request fails), one containing a `busy_pages` page 503 busy; `garbage` makes POST
    /blobs answer 200 with a body that is not an InspectResult; `busy` answers the first N
    requests with 503 busy; `evict` empties the cache once before the first page request; `rows`
    answers POST /sheet/{sha}/rows (start 0-based, end exclusive), empty by default.
    """

    def __init__(
        self,
        pages: int = 3,
        kind: str = "pdf",
        scanned: frozenset[int] = frozenset(),
        reject: str | None = None,
        crash_pages: frozenset[int] = frozenset(),
        timeout_pages: frozenset[int] = frozenset(),
        busy_pages: frozenset[int] = frozenset(),
        garbage: bool = False,
        busy: int = 0,
        evict: bool = False,
        sheets_meta: list[dict[str, object]] | None = None,
        rows: list[list[object]] | dict[int, list[list[object]]] | None = None,
    ) -> None:
        self.n_pages, self.kind, self.scanned = pages, kind, scanned
        self.reject, self.crash_pages, self.busy, self.evict = reject, crash_pages, busy, evict
        self.sheets_meta, self.timeout_pages = sheets_meta, timeout_pages
        self.busy_pages, self.garbage = busy_pages, garbage
        self.rows = rows or []
        self.cache: set[str] = set()
        self.calls: list[str] = []  # "METHOD /path?query" per request
        self.transport = httpx2.MockTransport(self.handler)

    def count(self, prefix: str) -> int:
        return sum(c.startswith(prefix) for c in self.calls)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}?{request.url.query.decode()}")
        if self.busy:
            self.busy -= 1
            return _json(503, {"reason": "busy"})
        if request.method == "POST" and path == "/blobs":
            if self.reject:
                return _json(422, {"reason": self.reject})
            if self.garbage:
                return _json(200, {"kind": "pdf"})
            sha = hashlib.sha256(request.content).hexdigest()
            self.cache.add(sha)
            pages = None if self.kind in ("xlsx", "xls", "csv") else self.n_pages
            return _json(
                200,
                {
                    "sha256": sha,
                    "size": len(request.content),
                    "kind": self.kind,
                    "pages": pages,
                    "sheets": len(self.sheets_meta) if self.sheets_meta else None,
                    "sheets_meta": self.sheets_meta,
                    "flags": [],
                },
            )
        sha = path.split("/")[2]
        if self.evict:
            self.evict = False
            self.cache.clear()
        if sha not in self.cache:
            return _json(404, {"reason": "not_found"})
        if request.method == "GET":
            return httpx2.Response(200)
        start = int(request.url.params["start"])
        end = int(request.url.params["end"])
        if path.startswith("/sheet/"):
            rows = self.rows
            if isinstance(rows, dict):  # per sheet index
                rows = rows.get(int(request.url.params.get("sheet", "0")), [])
            return _json(200, {"rows": rows[start:end]})
        if any(start <= p <= end for p in self.crash_pages):
            return _json(422, {"reason": "corrupt"})
        if any(start <= p <= end for p in self.timeout_pages):
            return _json(503, {"reason": "timeout"})
        if any(start <= p <= end for p in self.busy_pages):
            return _json(503, {"reason": "busy"})
        return _json(200, {"pages": [self.page(n) for n in range(start, end + 1)]})

    def page(self, n: int) -> dict[str, object]:
        ocr = self.kind == "image" or n in self.scanned
        spans = [
            {"text": f"Invoice page {n}", "bbox": [50, 100, 400, 130], "conf": 1.0},
            {"text": "10.00", "bbox": [800, 101, 900, 130], "conf": 1.0},
        ]
        return {
            "page_no": n,
            "width": 1000,
            "height": 1400,
            "spans": spans,  # still present on needs_ocr pages (contracts §3)
            "needs_ocr": ocr,
            "reason": "no_text" if ocr else None,
            "char_count": 20,
            "bad_char_ratio": 0.0,
            "hidden_text": False,
            "image_coverage": 0.1,
            "truncated_spans": False,
            "png_b64": base64.b64encode(FAKE_PNG).decode(),
        }


class FakeOcr:
    """The OCR service: `fail` answers the first N calls with 503 busy; `rotate` returns a
    replacement image (png_b64) of a different size; `reject` answers 422 {reason}."""

    def __init__(self, fail: int = 0, rotate: bool = False, reject: str | None = None) -> None:
        self.fail, self.rotate, self.reject = fail, rotate, reject
        self.calls = 0
        self.transport = httpx2.MockTransport(self.handler)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        if self.fail:
            self.fail -= 1
            return _json(503, {"reason": "busy"})
        if self.reject:
            return _json(422, {"reason": self.reject})
        w, h = (1400, 1000) if self.rotate else (1000, 1400)
        return _json(
            200,
            {
                "engine": "rapidocr",
                "width": w,
                "height": h,
                "spans": [
                    {"text": "OCR TOTAL", "bbox": [40, 200, 300, 240], "conf": 0.91},
                    {"text": "42.00", "bbox": [700, 202, 820, 238], "conf": 0.88},
                ],
                "rotation_applied": 90 if self.rotate else 0,
                "png_b64": base64.b64encode(ROTATED_PNG).decode() if self.rotate else None,
                "quality": {"blur": 120.0, "mean_conf": 0.895},
            },
        )
