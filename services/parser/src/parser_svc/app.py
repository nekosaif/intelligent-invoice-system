"""Parser HTTP API. Every byte of an upload is parsed in a child process (run_child), never here.

Error semantics (contracts §3, ruling R30; callers key on the status, every error body is {"reason": ...}):
  422 the file itself is bad. Child outcome mapping: a Reject the child raises; the child hitting its own
      RLIMIT_AS / RLIMIT_FSIZE (too_large, or bad_range for rows); any other exception in the child
      (corrupt); the child dying of SIGSEGV/SIGBUS/SIGILL/SIGFPE/SIGABRT/SIGTRAP (corrupt). Also bad_range.
  404 not_found: the blob is not cached, also when it was evicted mid-request -> re-post, retry.
  503 busy | timeout: shared limits and load -> retry with backoff. busy = cache or scratch tmpfs full
      (ENOSPC), no child slot within Limits.child_wait_s, spawn failure, the child killed by SIGKILL that
      the parent did not send (OOM killer) or by another signal, or garbage output; timeout = the parent's
      deadline (the parent kills the child).
  500 error: a bug in this server.

Ranges: pages `start`/`end` are 1-based inclusive and `end` omitted means only `start`; rows `start` is
0-based, `end` exclusive and omitted means start + 5000. Rows per call are at most
min(5000, 500000 // n_cols) (n_cols from sheets_meta); more -> 422 {"reason": "bad_range", "max_rows": N}.
Callers always send `end`.
"""
import base64
import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .cache import Busy, Cache
from .limits import Limits, Reject, Unavailable
from .sniff import Kind

_EXT_KINDS: dict[str, Kind] = {
    "pdf": "pdf", "png": "image", "jpg": "image", "jpeg": "image", "tif": "image", "tiff": "image",
    "webp": "image", "gif": "image", "bmp": "image", "xlsx": "xlsx", "xlsm": "xlsx", "xls": "xls",
    "csv": "csv", "tsv": "csv", "txt": "csv",
}
CHILD_CMD = [sys.executable, "-m", "parser_svc.inspect_child"]  # tests swap this for a hanging/crashing child
PAGES_CMD = [sys.executable, "-m", "parser_svc.pages_child"]
SHEET_CMD = [sys.executable, "-m", "parser_svc.sheet"]
MAX_ROWS_PER_CALL = 5000
MAX_PAGES_PER_CALL = 8
UPLOAD_GROW = 8 << 20  # reservation step for an upload that sends more than its Content-Length declared
_REASONS = {404: "not_found", 405: "method_not_allowed"}
_CRASH = {-signal.SIGSEGV, -signal.SIGBUS, -signal.SIGILL, -signal.SIGFPE, -signal.SIGABRT,  # the file broke a parser
          -signal.SIGTRAP}  # pdfium crash traps
log = logging.getLogger("parser_svc")


def run_child(path: Path, limits: Limits, cmd: list[str] | None = None, args: tuple[str, ...] = (),
              timeout: float | None = None) -> dict:
    """Run a parse step in a killable process (it caps itself: limits.child_main) and map its outcome
    as the module docstring says."""
    try:
        p = subprocess.run([*(cmd or CHILD_CMD), str(path), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=timeout or limits.parse_timeout_s,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)})  # kills it on timeout
    except subprocess.TimeoutExpired:
        log.warning("parse child timeout")  # error code only, never content
        raise Unavailable("timeout") from None
    except OSError:  # fork/exec failed: pids_limit, ENOMEM
        log.warning("parse child spawn failed")
        raise Unavailable("busy") from None
    if p.returncode in _CRASH:
        log.warning("parse child crashed rc=%s", p.returncode)
        raise Reject("corrupt")
    try:
        out = json.loads(p.stdout.decode().strip().splitlines()[-1])
        if p.returncode != 0 or not isinstance(out, dict):
            raise ValueError
    except Exception:  # SIGKILL we did not send (OOM killer), EXIT_BUSY (tmpfs full), garbage
        log.warning("parse child failed rc=%s", p.returncode)
        raise Unavailable("busy") from None
    if "reject" in out:
        raise Reject(str(out["reject"]), {"max_rows": out["max_rows"]} if "max_rows" in out else None)
    return out


def create_app(limits: Limits | None = None, cache_dir: Path | None = None) -> FastAPI:
    limits = limits or Limits.from_env()
    cache = Cache(cache_dir or Path(os.environ.get("CACHE_DIR", "/tmp/blobs")), limits.cache_bytes, limits.tmpfs_bytes)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.limits, app.state.cache = limits, cache
    slots = threading.BoundedSemaphore(limits.max_children)  # per worker process (gunicorn -w 2)

    def child(path: Path, cmd: list[str] | None = None, args: tuple[str, ...] = (), timeout: float | None = None) -> dict:
        if not slots.acquire(timeout=limits.child_wait_s):
            raise Unavailable("busy")
        try:
            return run_child(path, limits, cmd, args, timeout)
        except (Reject, Unavailable):
            if not path.exists():  # evicted between cache.get and the child opening it
                raise HTTPException(404) from None
            raise
        finally:
            slots.release()

    @app.exception_handler(Reject)
    async def _reject(_: Request, e: Reject) -> JSONResponse:
        return JSONResponse({"reason": e.reason, **e.extra}, status_code=422)

    @app.exception_handler(Unavailable)
    async def _unavailable(_: Request, e: Unavailable) -> JSONResponse:
        return JSONResponse({"reason": e.reason}, status_code=503)

    @app.exception_handler(Busy)
    async def _busy(_: Request, e: Busy) -> JSONResponse:
        return JSONResponse({"reason": "busy"}, status_code=503)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, e: StarletteHTTPException) -> JSONResponse:
        return JSONResponse({"reason": _REASONS.get(e.status_code, "error")}, status_code=e.status_code)

    @app.middleware("http")
    async def _error(request: Request, call_next):
        """Last resort for bugs: 500 {"reason": "error"}, logging the exception type only (a message or a
        traceback can quote content). Returns instead of re-raising, so no server logs a traceback either."""
        try:
            return await call_next(request)
        except Exception as e:
            log.error("unhandled %s", type(e).__name__)
            return JSONResponse({"reason": "error"}, status_code=500)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:  # async: on the event loop, never queued behind parsing threads
        return {"status": "ok"}

    def _blob(sha256: str) -> Path:
        blob = cache.get(sha256)
        if blob is None:
            raise HTTPException(404)
        return blob

    def _scratch(prefix: str) -> Path:
        try:
            return Path(tempfile.mkdtemp(prefix=prefix, dir=cache.scratch))  # same tmpfs, counted by make_room
        except OSError:
            raise Unavailable("busy") from None

    @app.post("/blobs")
    async def post_blob(request: Request) -> dict:
        h, size = hashlib.sha256(), 0
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise Reject("bad_range") from None
        if declared > limits.max_file_bytes:
            raise Reject("too_large")
        try:
            tmp = await run_in_threadpool(cache.reserve, declared)  # counted before a byte arrives, so concurrent uploads cannot overbook
        except OSError:
            raise Unavailable("busy") from None
        reserved, out = declared, None
        try:
            try:
                with open(tmp, "r+b") as f:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > limits.max_file_bytes:
                            raise Reject("too_large")
                        if size > reserved:
                            reserved = min(size + UPLOAD_GROW, limits.max_file_bytes)
                            await run_in_threadpool(cache.extend, tmp, reserved)
                        h.update(chunk)
                        f.write(chunk)
                    f.truncate(size)  # drop the unused reservation before hashing consumers see the file
            except OSError:  # ENOSPC etc.; finally below removes the partial file
                raise Unavailable("busy") from None
            if size == 0:
                raise Reject("empty")
            out = _scratch("sheet-")  # where a workbook is opened under its sniffed extension
            info = await run_in_threadpool(child, tmp, None, (str(out),))
            name = request.headers.get("x-declared-name", "")
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            flags = ["extension_mismatch"] if ext and _EXT_KINDS.get(ext) != info["kind"] else []
            flags += [f for f in info.get("flags", []) if f == "permissions_encrypted"]  # known flags only
            result = {"sha256": h.hexdigest(), "size": size, "kind": info["kind"], "pages": info["pages"],
                      "sheets": info.get("sheets"), "sheets_meta": info.get("sheets_meta"), "flags": flags}
            try:
                await run_in_threadpool(cache.put, tmp, result["sha256"])
            except OSError:
                raise Unavailable("busy") from None
            return result
        finally:
            tmp.unlink(missing_ok=True)
            if out:
                shutil.rmtree(out, ignore_errors=True)

    def _pages(kind: str, sha256: str, start: str, end: str | None, dpi: str) -> dict:
        try:
            s, d = int(start), int(dpi)
            e = int(end) if end is not None else s  # no end: just the start page
        except ValueError:
            raise Reject("bad_range") from None
        if s < 1 or e < s or e - s + 1 > MAX_PAGES_PER_CALL or not 72 <= d <= 400:
            raise Reject("bad_range")
        blob = _blob(sha256)
        out = _scratch("pages-")
        try:
            res = child(blob, PAGES_CMD, (kind, str(s), str(e), str(d), str(out)), limits.page_timeout_s)
            try:
                if [p["page_no"] for p in res["pages"]] != list(range(s, e + 1)):
                    raise ValueError
                for p in res["pages"]:  # path built from the requested range, never from the manifest
                    p["png_b64"] = base64.b64encode((out / f"{p['page_no']}.png").read_bytes()).decode()
            except (KeyError, TypeError, ValueError, OSError):  # our child misbehaved: not the file's fault
                raise Unavailable("busy") from None
            return res
        finally:
            shutil.rmtree(out, ignore_errors=True)

    @app.post("/pdf/{sha256}/pages")
    def pdf_pages(sha256: str, start: str = "1", end: str | None = None, dpi: str = "300") -> dict:
        return _pages("pdf", sha256, start, end, dpi)

    @app.post("/image/{sha256}/pages")
    def image_pages(sha256: str, start: str = "1", end: str | None = None) -> dict:
        return _pages("image", sha256, start, end, "300")

    @app.get("/sheet/{sha256}")
    def sheet_meta(sha256: str) -> dict:
        blob = _blob(sha256)
        out = _scratch("sheet-")
        try:  # same deadline as POST /blobs, which ran the same metadata pass: accepted means readable
            return child(blob, SHEET_CMD, ("meta", str(out)), limits.parse_timeout_s)
        finally:
            shutil.rmtree(out, ignore_errors=True)

    @app.post("/sheet/{sha256}/rows")
    def sheet_rows(sha256: str, sheet: str = "0", start: str = "0", end: str | None = None) -> Response:
        try:
            i, s = int(sheet), int(start)
            e = int(end) if end is not None else s + MAX_ROWS_PER_CALL
        except ValueError:
            raise Reject("bad_range") from None
        if i < 0 or s < 0 or e <= s or e - s > MAX_ROWS_PER_CALL:
            raise Reject("bad_range")
        blob = _blob(sha256)
        out = _scratch("sheet-")
        try:
            child(blob, SHEET_CMD, ("rows", str(i), str(s), str(e), str(out)), limits.sheet_timeout_s)
            try:  # the child's bytes, size-capped by its RLIMIT_FSIZE: never parsed or re-serialised here
                return Response((out / "rows.json").read_bytes(), media_type="application/json")
            except OSError:
                raise Unavailable("busy") from None
        finally:
            shutil.rmtree(out, ignore_errors=True)

    @app.get("/blobs/{sha256}")
    def get_blob(sha256: str) -> Response:
        _blob(sha256)
        return Response(status_code=200)

    return app
