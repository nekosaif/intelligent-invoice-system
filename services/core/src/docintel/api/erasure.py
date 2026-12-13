"""Erasure and page images (spec §12, §14; contracts §1, §8).

DELETE /files/{id} (admin) erases a file and everything derived from it, in one transaction
(ruling R36): lock the file row, capture its invoices and take their duplicate-key locks
(as PATCH does), delete reconciliations naming it, its documents (cascading to invoices, line
items, issues, extraction runs) and pages, erase the invoices' corrections, re-check
duplicates on the invoices that paired with them, blank the stage metrics, mark the file
deleted with its wrapped key, original name and hash gone, and write the audit
row (IDs only). After the commit the blobs are deleted; a failure there is logged with IDs and
retried by `docintel.cli retention` (without the wrapped key the objects are unreadable anyway).

GET /files/{id}/pages/{n}/image (viewer) returns the stored page PNG, decrypted with the file's
key, never cached by the browser.
"""

import logging
from typing import Annotated
from uuid import UUID

from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from sqlalchemy import delete, func, or_, select, text, update

from docintel import blob
from docintel.auth.audit import audit_row
from docintel.auth.deps import Me, client_ip, require_role
from docintel.db.models import (
    Document,
    File,
    Invoice,
    Page,
    Reconciliation,
    StageRun,
)
from docintel.db.session import session_scope
from docintel.validation.review import Key, counterparts, recheck_duplicates, related_keys
from docintel.validation.rules import lock_duplicate_key

log = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])
PNG_HEADERS = {"Cache-Control": "private, no-store"}


class Busy(Exception):
    """The file is being processed: erasure would race the pipeline (contracts §2)."""


async def erase_file(file_id: UUID, user_id: UUID | None, ip: str | None) -> bool:
    """Erase one live file; False when there is none with this id. Raises Busy while the file
    is processing. Used by the route and by retention (user_id None)."""
    async with session_scope() as s:
        f = (
            await s.execute(
                select(File).where(File.id == file_id, File.deleted_at.is_(None)).with_for_update()
            )
        ).scalar_one_or_none()
        if f is None:
            return False
        if f.status == "processing":
            raise Busy
        prefix = f.blob_prefix
        invs = (
            await s.execute(
                select(
                    Invoice.id,
                    Invoice.supplier_norm,
                    Invoice.number_norm,
                    Invoice.total,
                    Invoice.invoice_date,
                )
                .join(Document, Document.id == Invoice.document_id)
                .where(Document.file_id == file_id)
            )
        ).all()
        keys = [Key(*i[1:]) for i in invs]
        # The duplicate re-check below moves counterparts' issues: take the same advisory
        # locks as PATCH, in sorted order (contracts §2, R47), before anything is deleted.
        for key in sorted(await related_keys(s, file_id, *keys)):
            await lock_duplicate_key(s, *key)
        await s.execute(
            delete(Reconciliation).where(
                or_(Reconciliation.left_file_id == file_id, Reconciliation.right_file_id == file_id)
            )
        )
        await s.execute(delete(Document).where(Document.file_id == file_id))
        await s.execute(delete(Page).where(Page.file_id == file_id))
        if invs:
            ids = [i.id for i in invs]
            await s.execute(text("SELECT erase_corrections(CAST(:ids AS uuid[]))"), {"ids": ids})
            # file_id never matches an invoice id: our own invoices are already gone.
            for other in await counterparts(s, file_id, *keys):
                await recheck_duplicates(s, other)
        # Stage rows keep their timings for /stats; metrics can hold sheet names.
        await s.execute(update(StageRun).where(StageRun.file_id == file_id).values(metrics=None))
        await s.execute(
            update(File)
            .where(File.id == file_id)
            .values(deleted_at=func.now(), wrapped_dek=None, original_name="", sha256=None)
        )
        s.add(audit_row(user_id, "file.delete", "file", file_id, ip))
    try:
        await blob.delete_prefix(prefix + "/")
    except Exception as e:
        log.warning(
            "erasure blob delete failed; retention retries it",
            extra={"file_id": str(file_id), "error": type(e).__name__},
        )
    return True


@router.delete("/{file_id}", status_code=204, description="409 busy while processing.")
async def delete_file(
    file_id: UUID, request: Request, me: Annotated[Me, Depends(require_role("admin"))]
) -> Response:
    try:
        found = await erase_file(file_id, me.id, client_ip(request))
    except Busy:
        raise HTTPException(409, "busy") from None
    if not found:
        raise HTTPException(404, "not_found")
    return Response(status_code=204)


@router.get(
    "/{file_id}/pages/{n}/image",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
async def page_image(
    file_id: UUID,
    n: Annotated[int, Path(ge=1, le=2**31 - 1)],
    _: Annotated[Me, Depends(require_role("viewer"))],
) -> Response:
    async with session_scope() as s:
        row = (
            await s.execute(
                select(Page.image_key, File.wrapped_dek, File.blob_prefix)
                .join(File, File.id == Page.file_id)
                .where(Page.file_id == file_id, Page.page_no == n, File.deleted_at.is_(None))
            )
        ).one_or_none()
    if row is None or row.image_key is None or row.wrapped_dek is None:
        raise HTTPException(404, "not_found")
    dek = blob.unwrap(row.wrapped_dek, row.blob_prefix.encode())
    # ponytail: read whole (a page PNG is a few MB) so a missing object is a 404, not a broken
    # 200; stream it if page images grow.
    try:
        png = await blob.get_bytes(row.image_key, dek)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            raise HTTPException(404, "not_found") from None
        raise
    return Response(png, media_type="image/png", headers=PNG_HEADERS)
