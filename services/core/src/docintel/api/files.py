"""Files API (contracts §1, §9): upload, list, detail, reprocess, segment edits.

Upload streams every multipart part straight into the blob store (blob.put_stream) while
hashing it; no part is ever held whole in memory or spooled to /tmp. The same bytes as a live
file resolve to `duplicate_of` through INSERT ... ON CONFLICT (contracts §2), not a lookup."""

import logging
import re
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy import Select, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from docintel import blob
from docintel.auth import ratelimit
from docintel.auth.audit import audit
from docintel.auth.deps import Me, client_ip, require_role
from docintel.db.models import Document, File, Invoice, Page, StageRun
from docintel.db.session import session_scope
from docintel.errors import PermanentError
from docintel.pipeline import document
from docintel.pipeline.workflows import enqueue_file

log = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])

MAX_PARTS = 50
_NAME_BAD = re.compile(r"[\x00-\x1f\x7f/\\]")

FileStatus = Literal[
    "uploaded", "processing", "completed", "completed_with_errors", "failed", "rejected"
]


class InvoiceCounts(BaseModel):
    total: int
    needs_review: int
    approved: int
    rejected: int


class FileSummary(BaseModel):
    id: UUID
    original_name: str
    kind: str | None
    size_bytes: int
    status: str
    error_code: str | None
    page_count: int | None
    pages_done: int
    current_stage: str | None
    duplicate_of: UUID | None = None
    invoice_counts: InvoiceCounts
    documents_failed: int
    created_at: datetime
    updated_at: datetime


class StageRunOut(BaseModel):
    stage: str
    status: str
    attempt: int
    run_no: int
    duration_ms: int | None
    error_code: str | None
    document_id: UUID | None
    started_at: datetime


class DocumentSummary(BaseModel):
    id: UUID
    page_from: int
    page_to: int
    status: str
    error_code: str | None
    invoice_id: UUID | None
    uncertain_split: bool


class FileDetail(FileSummary):
    stages: list[StageRunOut]
    documents: list[DocumentSummary]
    run_no: int


class FileList(BaseModel):
    items: list[FileSummary]
    total: int


def _summary_query() -> Select[Any]:
    pages_done = select(func.count()).where(Page.file_id == File.id).scalar_subquery()
    current = (
        select(StageRun.stage)
        .where(
            StageRun.file_id == File.id,
            StageRun.run_no == File.run_no,
            StageRun.status == "running",
            File.status == "processing",
        )
        .order_by(StageRun.started_at.desc(), StageRun.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    invoices = (
        select(func.count())
        .select_from(Invoice)
        .join(Document, Document.id == Invoice.document_id)
        .where(Document.file_id == File.id)
    )

    def review(status: str, *also: str) -> Any:
        """Invoices in these review states; contracts §9: approved counts auto_approved too."""
        q = invoices.where(Invoice.review_status.in_((status, *also)))
        return q.scalar_subquery().label(status)

    failed = (
        select(func.count())
        .where(Document.file_id == File.id, Document.status == "failed")
        .scalar_subquery()
    )
    return select(
        File,
        pages_done.label("pages_done"),
        current.label("current_stage"),
        invoices.scalar_subquery().label("invoices_total"),
        review("needs_review"),
        review("approved", "auto_approved"),
        review("rejected"),
        failed.label("documents_failed"),
    ).where(File.deleted_at.is_(None))


def _summary(row: Any) -> dict[str, Any]:
    f: File = row[0]
    return {
        "id": f.id,
        "original_name": f.original_name,
        "kind": f.kind,
        "size_bytes": f.size_bytes,
        "status": f.status,
        "error_code": f.error_code,
        "page_count": f.page_count,
        "pages_done": row.pages_done,
        "current_stage": row.current_stage,
        "invoice_counts": {
            "total": row.invoices_total,
            "needs_review": row.needs_review,
            "approved": row.approved,
            "rejected": row.rejected,
        },
        "documents_failed": row.documents_failed,
        "created_at": f.created_at,
        "updated_at": f.updated_at,
    }


async def _summaries(ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    async with session_scope() as s:
        rows = (await s.execute(_summary_query().where(File.id.in_(ids)))).all()
    return {r[0].id: _summary(r) for r in rows}


# --- streaming multipart ----------------------------------------------------------------------


async def _parts(
    request: Request,
) -> AsyncIterator[tuple[bytes | None, str | None, AsyncIterator[bytes]]]:
    """(field name, filename, data) per part, parsed as the body arrives. Each part's data must
    be read to the end before the next part is produced."""
    ctype, opts = parse_options_header(request.headers.get("content-type", ""))
    boundary = opts.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary:
        raise HTTPException(422, {"code": "invalid_request", "detail": "multipart/form-data"})
    events: deque[tuple[str, bytes]] = deque()
    field, value = bytearray(), bytearray()
    headers: dict[bytes, bytes] = {}

    def on_header_field(d: bytes, s: int, e: int) -> None:
        field.extend(d[s:e])

    def on_header_value(d: bytes, s: int, e: int) -> None:
        value.extend(d[s:e])

    def on_header_end() -> None:
        headers[bytes(field).lower()] = bytes(value)
        field.clear()
        value.clear()

    def on_headers_finished() -> None:
        events.append(("part", headers.get(b"content-disposition", b"")))
        headers.clear()

    def on_part_data(d: bytes, s: int, e: int) -> None:
        events.append(("data", bytes(d[s:e])))

    def on_part_end() -> None:
        events.append(("end", b""))

    parser = MultipartParser(
        boundary,
        {
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )

    async def stream() -> AsyncIterator[tuple[str, bytes]]:
        try:
            async for chunk in request.stream():
                parser.write(chunk)
                while events:
                    yield events.popleft()
            parser.finalize()
        except MultipartParseError:
            raise HTTPException(422, {"code": "invalid_request", "detail": "multipart"}) from None
        while events:
            yield events.popleft()

    events_in = stream()

    async def data() -> AsyncIterator[bytes]:
        async for kind, val in events_in:
            if kind == "data":
                yield val
            elif kind == "end":
                return
        raise HTTPException(422, {"code": "invalid_request", "detail": "multipart"})

    async for kind, val in events_in:
        if kind == "part":
            _, disp = parse_options_header(val)
            filename = disp.get(b"filename")
            yield (
                disp.get(b"name"),
                (filename.decode("utf-8", "replace") if filename is not None else None),
                data(),
            )


def _clean_name(name: str) -> str:
    base = re.split(r"[/\\]", name)[-1]
    return _NAME_BAD.sub("_", base).strip()[:255] or "unnamed"


@dataclass
class _Staged:
    prefix: str
    dek: bytes
    name: str
    size: int = 0
    sha256: str = ""


async def _discard(staged: list[_Staged]) -> None:
    """Best effort: the request's own error matters more than a failed cleanup."""
    for st in staged:
        try:
            await blob.delete_prefix(st.prefix + "/")
        except Exception as e:
            log.warning("upload cleanup failed", extra={"error": type(e).__name__})


@router.post("", status_code=202)
async def upload(
    request: Request, user: Annotated[Me, Depends(require_role("reviewer"))]
) -> list[FileSummary]:
    max_bytes = request.app.state.settings.MAX_FILE_MB * 1024 * 1024
    staged: list[_Staged] = []
    try:
        async for name, filename, data in _parts(request):
            if name != b"files" or filename is None:
                raise HTTPException(422, {"code": "invalid_request", "detail": "files"})
            if len(staged) == MAX_PARTS:
                raise HTTPException(422, {"code": "too_many_files", "detail": f"max {MAX_PARTS}"})
            # spec §14 upload quota (F8): files per user per day, counted as each part starts
            limit = request.app.state.settings.UPLOAD_DAILY_LIMIT
            if not await ratelimit.hit(f"upload:{user.id}", limit, 86400):
                raise HTTPException(429, "rate_limited")
            st = _Staged(
                prefix=f"files/{uuid4().hex}", dek=blob.new_dek(), name=_clean_name(filename)
            )
            staged.append(st)  # before the upload, so a failure below still cleans it up
            st.size, st.sha256 = await blob.put_stream(
                f"{st.prefix}/original", data, st.dek, max_bytes
            )
        if not staged:
            raise HTTPException(422, {"code": "invalid_request", "detail": "files"})
    except PermanentError as e:  # put_stream: over MAX_FILE_MB
        await _discard(staged)
        raise HTTPException(413, e.code) from None
    except BaseException:
        await _discard(staged)
        raise

    order: list[tuple[UUID, bool]] = []  # (file id, is a duplicate)
    settled = 0  # parts whose row is committed or whose redundant blob is gone
    try:
        for st in staged:
            async with session_scope() as s:
                new_id = (
                    await s.execute(
                        pg_insert(File)
                        .values(
                            sha256=st.sha256,
                            original_name=st.name,
                            size_bytes=st.size,
                            blob_prefix=st.prefix,
                            wrapped_dek=blob.wrap(st.dek, st.prefix.encode()),
                            uploaded_by=user.id,
                        )
                        .on_conflict_do_nothing(
                            index_elements=["sha256"], index_where=File.deleted_at.is_(None)
                        )
                        .returning(File.id)
                    )
                ).scalar_one_or_none()
                if new_id is None:
                    existing = (
                        await s.execute(
                            select(File.id, File.run_no, File.status, File.size_bytes).where(
                                File.sha256 == st.sha256, File.deleted_at.is_(None)
                            )
                        )
                    ).one()
                    order.append((existing.id, True))
            if new_id is not None:
                settled += 1  # committed: the worker re-enqueues `uploaded` rows at startup
                order.append((new_id, False))
                await audit(user.id, "file.upload", "file", new_id, client_ip(request))
                await enqueue_file(new_id, 1, st.size)
            else:
                await blob.delete_prefix(st.prefix + "/")  # the bytes are already stored
                settled += 1
                if existing.status == "uploaded":  # F3: its own enqueue may have been lost
                    await enqueue_file(existing.id, existing.run_no, existing.size_bytes)
    except BaseException:
        await _discard(staged[settled:])  # parts that never got a row
        raise
    found = await _summaries([fid for fid, _ in order])
    return [FileSummary(**found[fid], duplicate_of=fid if dup else None) for fid, dup in order]


@router.get("")
async def list_files(
    _: Annotated[Me, Depends(require_role("viewer"))],
    status: FileStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> FileList:
    q = _summary_query()
    count = select(func.count()).select_from(File).where(File.deleted_at.is_(None))
    if status is not None:
        q, count = q.where(File.status == status), count.where(File.status == status)
    q = q.order_by(File.created_at.desc(), File.id.desc()).limit(limit).offset(offset)
    async with session_scope() as s:
        rows = (await s.execute(q)).all()
        total = (await s.execute(count)).scalar_one()
    return FileList(items=[FileSummary(**_summary(r)) for r in rows], total=total)


class FileLookup(BaseModel):
    exists: bool
    file_id: UUID | None
    status: str | None
    owner_is_caller: bool


LOOKUP_PER_MIN = 60


@router.get("/lookup", description="Admin preflight: is this content hash already uploaded?")
async def lookup_file(
    me: Annotated[Me, Depends(require_role("admin"))],
    sha256: Annotated[str, Query(pattern=r"^[0-9A-Fa-f]{64}$")],
) -> FileLookup:
    if not await ratelimit.hit(f"lookup:{me.id}", LOOKUP_PER_MIN, 60):
        raise HTTPException(429, "rate_limited")
    async with session_scope() as s:
        row = (
            await s.execute(
                select(File.id, File.status, File.uploaded_by).where(
                    File.sha256 == sha256.lower(), File.deleted_at.is_(None)
                )
            )
        ).first()
    if row is None:
        return FileLookup(exists=False, file_id=None, status=None, owner_is_caller=False)
    return FileLookup(
        exists=True, file_id=row.id, status=row.status, owner_is_caller=row.uploaded_by == me.id
    )


@router.get("/{file_id}")
async def get_file(
    file_id: UUID,
    _: Annotated[Me, Depends(require_role("viewer"))],
    all_runs: bool = False,
) -> FileDetail:
    async with session_scope() as s:
        row = (await s.execute(_summary_query().where(File.id == file_id))).one_or_none()
        if row is None:
            raise HTTPException(404, "not_found")
        f: File = row[0]
        stages_q = select(StageRun).where(StageRun.file_id == file_id)
        if not all_runs:
            stages_q = stages_q.where(StageRun.run_no == f.run_no)
        stages = (await s.execute(stages_q.order_by(StageRun.started_at, StageRun.id))).scalars()
        docs = await s.execute(
            select(Document, Invoice.id)
            .outerjoin(Invoice, Invoice.document_id == Document.id)
            .where(Document.file_id == file_id)
            .order_by(Document.page_from)
        )
        return FileDetail(
            **_summary(row),
            run_no=f.run_no,
            stages=[
                StageRunOut(
                    stage=r.stage,
                    status=r.status,
                    attempt=r.attempt,
                    run_no=r.run_no,
                    duration_ms=r.duration_ms,
                    error_code=r.error_code,
                    document_id=r.document_id,
                    started_at=r.started_at,
                )
                for r in stages
            ],
            documents=[
                DocumentSummary(
                    id=d.id,
                    page_from=d.page_from,
                    page_to=d.page_to,
                    status=d.status,
                    error_code=d.error_code,
                    invoice_id=inv_id,
                    uncertain_split=d.uncertain_split,
                )
                for d, inv_id in docs
            ],
        )


# --- reprocess and segment edits (Task 18) ----------------------------------------------------

BUSY = ("uploaded", "processing")


class ReprocessBody(BaseModel):
    only_failed: bool = True


class SegmentsBody(BaseModel):
    segments: list[tuple[int, int]] = Field(max_length=10_000)


async def _locked(s: AsyncSession, file_id: UUID) -> File:
    """The live file row, locked; 404 or 409 busy (contracts §2)."""
    f = await s.scalar(
        select(File).where(File.id == file_id, File.deleted_at.is_(None)).with_for_update()
    )
    if f is None:
        raise HTTPException(404, "not_found")
    if f.status in BUSY:
        raise HTTPException(409, "busy")
    return f


async def _rerun(s: AsyncSession, f: File) -> tuple[int, int]:
    """Next run: the worker picks it up as `uploaded` even if the enqueue below is lost."""
    run_no = f.run_no + 1
    await s.execute(
        update(File)
        .where(File.id == f.id)
        .values(run_no=run_no, status="uploaded", error_code=None)
    )
    return run_no, f.size_bytes


@router.post(
    "/{file_id}/reprocess",
    status_code=202,
    description="Re-run failed documents (or all with only_failed=false) as a new run. Human "
    "corrections survive. 409 busy while the file is processing.",
)
async def reprocess(
    file_id: UUID,
    request: Request,
    user: Annotated[Me, Depends(require_role("reviewer"))],
    body: ReprocessBody | None = None,
) -> FileDetail:
    only_failed = (body or ReprocessBody()).only_failed
    async with session_scope() as s:
        f = await _locked(s, file_id)
        docs = update(Document).where(Document.file_id == file_id)
        if only_failed:
            docs = docs.where(Document.status == "failed")
        await s.execute(docs.values(status="pending", error_code=None))
        run_no, size = await _rerun(s, f)
    await audit(user.id, "file.reprocess", "file", file_id, client_ip(request))
    await enqueue_file(file_id, run_no, size)
    return await get_file(file_id, user)


@router.put(
    "/{file_id}/segments",
    status_code=202,
    description="Set the documents' page ranges: ordered, non-overlapping, covering every "
    "non-blank page of 1..page_count. Documents whose range changed are replaced and re-run.",
)
async def put_segments(
    file_id: UUID,
    body: SegmentsBody,
    request: Request,
    user: Annotated[Me, Depends(require_role("reviewer"))],
) -> FileDetail:
    async with session_scope() as s:
        f = await _locked(s, file_id)
        blank = {
            p.page_no
            for p in await s.scalars(select(Page).where(Page.file_id == file_id))
            if not any(str(ln.get("text", "")).strip() for ln in p.lines or [])
        }
        if f.kind not in ("pdf", "image") or not document.check_segments(
            body.segments, f.page_count or 0, blank
        ):
            raise HTTPException(422, "invalid_segments")
        await document.apply_segments(s, file_id, [(a, b, None, False) for a, b in body.segments])
        run_no, size = await _rerun(s, f)
    await audit(user.id, "file.segments", "file", file_id, client_ip(request))
    await enqueue_file(file_id, run_no, size)
    return await get_file(file_id, user)
