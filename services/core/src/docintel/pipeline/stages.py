"""Pipeline stages 2-3 (spec §6): inspect and page acquisition, plus the `stage` recorder every
stage uses. Plain async functions; pipeline/workflows.py runs them as DBOS steps. Arguments and
results are IDs and numbers only; errors carry codes only (spec §14).

Each call is ONE stage attempt and writes one stage_runs row; the workflow retries a
TransientError (spec §6, contracts §3: 5 attempts, durable backoff RETRY_BASE_S x 2^n) and never
a PermanentError. Every write checks that the file's run_no is still the caller's
(contracts §2): a stale run raises StaleRun and stops."""

import functools
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import aiohttp
from botocore.exceptions import (  # type: ignore[import-untyped]
    ClientError,
    HTTPClientError,
)
from botocore.exceptions import (
    ConnectionError as BotoConnectionError,
)
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from docintel import blob
from docintel.clients.ocr import OcrClient
from docintel.clients.parser import InspectResult, ParserClient, RenderedPage
from docintel.db.models import File, Page, StageRun
from docintel.db.session import session_scope
from docintel.errors import PermanentError, TransientError
from docintel.limits import admit
from docintel.pipeline.layout import group_lines

log = logging.getLogger(__name__)

ATTEMPTS = 5
RETRY_BASE_S = 2.0
_EXT = re.compile(r"[a-z0-9]{1,5}")


class StaleRun(Exception):
    """The file was reprocessed, erased or deleted since this run started: stop writing."""


class PageRejected(PermanentError):
    """The OCR service refused one or more pages of a range (those pages only)."""


def as_transient(e: BaseException) -> TransientError | None:
    """Blob-store and database outages are transient (spec §6): retried like a 503."""
    if isinstance(e, ClientError):
        meta = e.response.get("ResponseMetadata") or {}
        status = int(meta.get("HTTPStatusCode") or 0)
        return TransientError("blob_unavailable") if status >= 500 or status == 429 else None
    if isinstance(e, (BotoConnectionError, HTTPClientError, aiohttp.ClientError)):
        return TransientError("blob_unavailable")
    if isinstance(e, (OperationalError, InterfaceError)) or (
        isinstance(e, DBAPIError) and e.connection_invalidated
    ):
        return TransientError("db_unavailable")
    return None


def _io[**P, T](fn: Callable[P, Awaitable[T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    """Maps blob/DB outages raised outside a stage block (loading, guards) to TransientError."""

    @functools.wraps(fn)
    async def inner(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            mapped = as_transient(e)
            if mapped is None:
                raise
            raise mapped from None

    return inner


@asynccontextmanager
async def stage(
    file_id: UUID,
    name: str,
    document_id: UUID | None = None,
    *,
    run_no: int | None = None,
    attempt: int | None = None,
    metrics: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """One stage_runs row for one attempt: `running` on entry, then `succeeded`, or `failed`
    with the error's code, plus duration_ms. Yields the row's metrics dict (IDs and numbers
    only), saved on exit. run_no defaults to the file's; attempt to 1 + earlier rows of this
    stage in this run (pass it when several batches share a stage)."""
    m: dict[str, Any] = dict(metrics or {})
    async with session_scope() as s:
        if run_no is None:
            run_no = (await s.execute(select(File.run_no).where(File.id == file_id))).scalar_one()
        mine = (
            StageRun.file_id == file_id,
            StageRun.run_no == run_no,
            StageRun.stage == name,
            StageRun.document_id.is_(None)
            if document_id is None
            else StageRun.document_id == document_id,
        )
        if attempt is None:
            earlier = select(func.count()).where(*mine)
            attempt = 1 + (await s.execute(earlier)).scalar_one()
        # A row still `running` for this attempt was cut off by a crash: DBOS re-runs the step.
        await s.execute(
            update(StageRun)
            .where(*mine, StageRun.attempt == attempt, StageRun.status == "running")
            .values(status="failed", error_code="interrupted")
        )
        row = StageRun(
            file_id=file_id,
            document_id=document_id,
            run_no=run_no,
            stage=name,
            status="running",
            attempt=attempt,
            metrics=m or None,
        )
        s.add(row)
        await s.flush()
        row_id = row.id
    t0 = time.monotonic()
    status, code = "succeeded", None
    try:
        yield m
    except (PermanentError, TransientError) as e:
        status, code = "failed", e.code
        raise
    except StaleRun:
        status, code = "failed", "stale_run"
        raise
    except BaseException as e:
        mapped = as_transient(e)
        status, code = "failed", mapped.code if mapped else "internal_error"
        if mapped:
            raise mapped from None
        raise
    finally:
        ms = int((time.monotonic() - t0) * 1000)
        async with session_scope() as s:
            await s.execute(
                update(StageRun)
                .where(StageRun.id == row_id)
                .values(status=status, duration_ms=ms, error_code=code, metrics=m or None)
            )
        log.info(
            "stage",
            extra={
                "file_id": str(file_id),
                "document_id": str(document_id) if document_id else None,
                "stage": name,
                "attempt": attempt,
                "status": status,
                "duration_ms": ms,
                "error_code": code,
            },
        )


@dataclass(frozen=True)
class _File:
    id: UUID
    sha256: str
    kind: str | None
    size: int
    prefix: str
    dek: bytes
    ext: str

    @property
    def original(self) -> str:
        return f"{self.prefix}/original"


async def _guard(s: AsyncSession, file_id: UUID, run_no: int) -> None:
    """Holds a share lock on the file row for the transaction, so run_no cannot move under it."""
    live = await s.execute(
        select(File.id)
        .where(File.id == file_id, File.run_no == run_no, File.deleted_at.is_(None))
        .with_for_update(read=True)
    )
    if live.first() is None:
        raise StaleRun


async def _load(file_id: UUID, run_no: int) -> _File:
    async with session_scope() as s:
        await _guard(s, file_id, run_no)
        f = (await s.execute(select(File).where(File.id == file_id))).scalar_one()
    if f.wrapped_dek is None:
        raise StaleRun
    ext = f.original_name.rsplit(".", 1)[-1].lower() if "." in f.original_name else ""
    return _File(
        id=f.id,
        sha256=f.sha256,
        kind=f.kind,
        size=f.size_bytes,
        prefix=f.blob_prefix,
        dek=blob.unwrap(f.wrapped_dek, f.blob_prefix.encode()),
        ext=ext if _EXT.fullmatch(ext) else "bin",
    )


async def _set_file(file_id: UUID, run_no: int, **values: Any) -> None:
    async with session_scope() as s:
        r = await s.execute(
            update(File)
            .where(File.id == file_id, File.run_no == run_no, File.deleted_at.is_(None))
            .values(**values)
        )
        if r.rowcount == 0:  # type: ignore[attr-defined]
            raise StaleRun


async def _post_blob(f: _File) -> InspectResult:
    """Stream the original from the blob store to the parser (POST /blobs)."""
    async with aclosing(blob.iter_stream(f.original, f.dek)) as chunks:
        res = await ParserClient().inspect(chunks, f.size, f.ext)
    if res.sha256 != f.sha256:
        raise PermanentError("blob_mismatch")
    return res


@_io
async def inspect(file_id: UUID, run_no: int, attempt: int) -> int:
    """Stage 2: the parser decides the real type and limits. Marks the file `processing`, stores
    kind and page_count, and returns the page count (0 for spreadsheets: Task 18 reads them).
    sheets_meta and parser flags go into the stage row's metrics."""
    f = await _load(file_id, run_no)
    await _set_file(file_id, run_no, status="processing", error_code=None)
    async with stage(file_id, "inspect", run_no=run_no, attempt=attempt) as m:
        res = await _post_blob(f)
        m["flags"] = res.flags
        if res.sheets_meta is not None:
            m["sheets_meta"] = [x.model_dump() for x in res.sheets_meta]
        pages = (res.pages or 0) if res.kind in ("pdf", "image") else None
        await _set_file(file_id, run_no, kind=res.kind, page_count=pages)
        return pages or 0


@_io
async def missing(file_id: UUID, start: int, end: int) -> list[int]:
    """Pages of start..end that have no row yet."""
    async with session_scope() as s:
        done = await s.execute(
            select(Page.page_no).where(
                Page.file_id == file_id, Page.page_no >= start, Page.page_no <= end
            )
        )
        return sorted(set(range(start, end + 1)) - set(done.scalars()))


async def _one(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def _store_page(f: _File, run_no: int, page: RenderedPage) -> None:
    """Text layer, or OCR when the parser says needs_ocr (its spans are then discarded) or the
    file is an image. An OCR replacement image (rotation, R14) becomes the page image. The PNG
    goes to {prefix}/pages/{n}.png under the file's key; the row commits on its own."""
    png = page.png()
    source: Literal["text_layer", "ocr"]
    if f.kind == "image" or page.needs_ocr:
        async with admit("ocr"):  # shared with the visible-text check (limits.py)
            o = await OcrClient().read(png)
        png = o.png() or png
        width, height, spans = o.width, o.height, o.spans
        source, engine, mean_conf = "ocr", o.engine, o.quality.mean_conf
        quality: dict[str, Any] = {
            **o.quality.model_dump(),
            "rotation_applied": o.rotation_applied,
            "ocr_reason": page.reason,
        }
    else:
        width, height, spans = page.width, page.height, page.spans
        source, engine, mean_conf = "text_layer", None, None
        quality = page.model_dump(
            include={
                "char_count",
                "bad_char_ratio",
                "hidden_text",
                "image_coverage",
                "truncated_spans",
            }
        )
    lines = group_lines(spans, page.page_no)
    key = f"{f.prefix}/pages/{page.page_no}.png"
    async with session_scope() as s:  # no PNG write for a stale run
        await _guard(s, f.id, run_no)
    await blob.put_stream(key, _one(png), f.dek, max_bytes=len(png))
    async with session_scope() as s:
        await _guard(s, f.id, run_no)
        await s.execute(
            pg_insert(Page)
            .values(
                file_id=f.id,
                page_no=page.page_no,
                source=source,
                engine=engine,
                image_key=key,
                width=width,
                height=height,
                lines=[ln.model_dump(mode="json") for ln in lines],
                quality=quality,
                mean_conf=mean_conf,
            )
            .on_conflict_do_nothing(index_elements=["file_id", "page_no"])
        )


@_io
async def acquire(file_id: UUID, run_no: int, start: int, end: int, attempt: int) -> None:
    """Stage 3, one attempt for pages start..end (≤ 8). Pages already stored are skipped, so a
    retried or restarted batch resumes where it stopped (nothing missing: no row is written).
    Pages are requested one at a time; the parser's PermanentError for a page stops the attempt
    (the pages before it are stored; the workflow then tries the missing pages alone),
    PageRejected after storing the rest when
    the OCR refused some pages, TransientError when the attempt should be retried."""
    todo = await missing(file_id, start, end)
    if not todo:
        return
    f = await _load(file_id, run_no)
    if f.kind not in ("pdf", "image"):
        raise PermanentError("not_paged")
    kind: Literal["pdf", "image"] = "pdf" if f.kind == "pdf" else "image"
    async with stage(
        file_id, "acquire", run_no=run_no, attempt=attempt, metrics={"pages": [start, end]}
    ) as m:
        refused: dict[int, str] = {}
        # One page per parser request (F1): a 300 DPI page PNG travels base64 in JSON, so an
        # 8-page response held ~8 PNGs at once per batch; one at a time bounds worker memory.
        for p in todo:
            [page] = await ParserClient().pages(kind, f.sha256, p, p, repost=lambda: _post_blob(f))
            try:
                await _store_page(f, run_no, page)
            except PermanentError as e:  # the OCR refused this image: this page only
                refused[page.page_no] = e.code
        if refused:
            m["refused"] = sorted(refused)
            raise PageRejected(next(iter(refused.values())))


@_io
async def finish(file_id: UUID, run_no: int, status: str, error_code: str | None) -> None:
    await _set_file(file_id, run_no, status=status, error_code=error_code)


@_io
async def uploaded_files() -> list[tuple[UUID, int, int]]:
    """(id, run_no, size) of files still `uploaded`: the API stored them but did not get to
    enqueue their workflow. Enqueueing again is idempotent (the workflow ID is fixed)."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                "SELECT id, run_no, size_bytes FROM files "
                "WHERE status = 'uploaded' AND deleted_at IS NULL"
            )
        )
        return [(r[0], r[1], r[2]) for r in rows]


@_io
async def stale_files(status: str, older_than_s: int) -> list[tuple[UUID, int, int]]:
    """(id, run_no, size) of live files in `status` not touched for older_than_s seconds."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                "SELECT id, run_no, size_bytes FROM files WHERE status = :st "
                "AND deleted_at IS NULL AND updated_at < now() - make_interval(secs => :age)"
            ),
            {"st": status, "age": older_than_s},
        )
        return [(r[0], r[1], r[2]) for r in rows]


@_io
async def interrupt(file_id: UUID, run_no: int) -> None:
    """A `processing` file whose run has no workflow left: failed, reprocessable (F4)."""
    async with session_scope() as s:
        await s.execute(
            update(File)
            .where(File.id == file_id, File.run_no == run_no, File.status == "processing")
            .values(status="failed", error_code="interrupted")
        )
        await s.execute(
            update(StageRun)
            .where(
                StageRun.file_id == file_id,
                StageRun.run_no == run_no,
                StageRun.status == "running",
            )
            .values(status="failed", error_code="interrupted")
        )
