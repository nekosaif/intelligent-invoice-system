"""POST /ocr (PNG body) -> OcrPage; GET /healthz -> {engine}.

Errors (contracts §3): every body is {"reason": ...}. 413 too_large; 422 not_a_png | too_many_pixels | bad_request;
503 busy (engine failure, or more than --limit-concurrency requests in this worker); 500 error (a bug).
Logs carry the engine, durations, span counts and exception TYPES only: never document text, messages or tracebacks.
"""
import base64
import importlib
import io
import logging
import time
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from .engines import Engine, PaddleVLEngine, RapidOcrEngine, Settings, Span
from .preprocess import BadImage, fix_rotation, load_png, quality

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ocr")
_REASONS = {404: "not_found", 405: "method_not_allowed"}
_BUSY = b'{"reason":"busy"}'


class Quality(BaseModel):
    blur: float
    mean_conf: float


class OcrPage(BaseModel):
    engine: str
    width: int
    height: int
    spans: list[Span]
    rotation_applied: Literal[0, 90, 180, 270]
    png_b64: str | None
    quality: Quality


async def busy_503(scope, receive, send) -> None:
    """Stands in for uvicorn's --limit-concurrency answer (a hard-coded text/plain 503) so it is {"reason": "busy"}."""
    await send({"type": "http.response.start", "status": 503, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(_BUSY)).encode()), (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": _BUSY, "more_body": False})


def _patch_uvicorn_busy() -> None:
    # ponytail: uvicorn has no hook for this body; each protocol module imports service_unavailable by name, so swap
    # the module attribute. Re-check on a uvicorn upgrade (the test fails if the name moves).
    for name in ("h11_impl", "httptools_impl", "zttp_impl", "zttp_h2_impl"):
        try:
            importlib.import_module(f"uvicorn.protocols.http.{name}").service_unavailable = busy_503
        except ImportError:  # httptools / zttp are not installed in the image (auto -> h11)
            pass


def _page(img: Image.Image, eng: Engine, rotate: bool) -> OcrPage:
    out, angle, spans = fix_rotation(img, eng, rotate)
    png_b64 = None
    if out is not img:  # rotated, or the engine returned its own frame: boxes need that image
        buf = io.BytesIO()
        out.save(buf, "PNG")
        png_b64 = base64.b64encode(buf.getvalue()).decode()
    return OcrPage(engine=eng.name, width=out.width, height=out.height, spans=spans, rotation_applied=angle,
                   png_b64=png_b64, quality=Quality(**quality(out, spans)))


def _process(img: Image.Image, eng: Engine, rapid: Engine, rotate: bool) -> OcrPage:
    """Contracts §3: if the GPU engine fails (error, timeout, length stop), the whole page is read with RapidOCR and
    the response says engine "rapidocr" (never mixed engines inside one rotation pass)."""
    if eng is not rapid:
        try:
            return _page(img, eng, rotate)
        except Exception as e:
            log.warning("ocr engine=%s failed (%s), page read with %s", eng.name, type(e).__name__, rapid.name)
    return _page(img, rapid, rotate)


def create_app(settings: Settings | None = None, engine: Engine | None = None, fallback: Engine | None = None) -> FastAPI:
    s = settings or Settings()
    rapid = fallback or RapidOcrEngine()
    eng = engine or (PaddleVLEngine(s.VLLM_OCR_URL, s.VLLM_OCR_MODEL, s.VLLM_OCR_TIMEOUT_S)
                     if s.OCR_ENGINE == "paddleocr_vl" else rapid)
    _patch_uvicorn_busy()
    app = FastAPI(title="ocr", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> JSONResponse:
        return JSONResponse({"reason": _REASONS.get(e.status_code, "error")}, status_code=e.status_code)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, e: RequestValidationError) -> JSONResponse:
        return JSONResponse({"reason": "bad_request"}, status_code=422)

    @app.middleware("http")
    async def _error(request: Request, call_next):
        """Last resort for bugs: 500 {"reason": "error"}, type only in the log; returns instead of re-raising, so
        uvicorn logs no traceback (a traceback can quote document text)."""
        try:
            return await call_next(request)
        except Exception as e:
            log.error("unhandled %s", type(e).__name__)
            return JSONResponse({"reason": "error"}, status_code=500)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"engine": eng.name}

    @app.post("/ocr", response_model=OcrPage)
    async def ocr(request: Request, rotation: Literal["on", "off"] = "on"):
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > s.MAX_BODY_BYTES:
            return JSONResponse({"reason": "too_large"}, status_code=413)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > s.MAX_BODY_BYTES:
                return JSONResponse({"reason": "too_large"}, status_code=413)
        try:
            img = await run_in_threadpool(load_png, bytes(body), s.MAX_PIXELS)  # decode is CPU work: off the event loop
        except BadImage as e:
            return JSONResponse({"reason": str(e)}, status_code=422)

        t0 = time.perf_counter()
        try:
            page = await run_in_threadpool(_process, img, eng, rapid, rotation == "on")
        except Exception as e:  # RapidOCR itself failed: transient for the caller, no traceback in the log
            log.error("ocr engine=%s error %s", rapid.name, type(e).__name__)
            return JSONResponse({"reason": "busy"}, status_code=503)
        log.info("ocr engine=%s ms=%d spans=%d rotation=%d", page.engine, (time.perf_counter() - t0) * 1000,
                 len(page.spans), page.rotation_applied)
        return page

    return app
