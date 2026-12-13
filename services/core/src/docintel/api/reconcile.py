"""Cross-verification (spec §9, contracts §8).

POST /reconciliations (reviewer) runs reconcile.match over the invoices of two finished files
(`completed` or `completed_with_errors`, else 409 not_completed) and stores a snapshot:
one `reconciliations` row and one `reconciliation_items` row per outcome, whose `diffs` jsonb
holds `{"diffs": {...}, "notes": [...]}`. GET /reconciliations/{id} and GET /reconciliations
(newest first) read it back (viewer); the summary is counted on read. Erasing a file deletes
the reconciliations that name it.
"""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.auth.deps import Me, require_role
from docintel.db.models import (
    Document,
    File,
    Invoice,
    LineItem,
    Reconciliation,
    ReconciliationItem,
)
from docintel.db.session import session_scope
from docintel.reconcile.match import Inv, reconcile

router = APIRouter(prefix="/reconciliations", tags=["reconciliations"])
FINISHED = ("completed", "completed_with_errors")
Outcome = Literal["match", "mismatch", "missing_left", "missing_right"]


class ReconcileBody(BaseModel):
    left_file_id: UUID
    right_file_id: UUID


class Summary(BaseModel):
    match: int = 0
    mismatch: int = 0
    missing_left: int = 0
    missing_right: int = 0


class ItemOut(BaseModel):
    left_id: UUID | None
    right_id: UUID | None
    outcome: Outcome
    diffs: dict[str, tuple[str | None, str | None]]
    notes: list[str]


class ReconciliationOut(BaseModel):
    id: UUID
    left_file_id: UUID
    right_file_id: UUID
    created_at: datetime
    summary: Summary


class ReconciliationDetail(ReconciliationOut):
    items: list[ItemOut]


class ReconciliationList(BaseModel):
    items: list[ReconciliationOut]
    total: int


async def _invoices(s: AsyncSession, file_id: UUID) -> list[Inv]:
    rows = (
        await s.execute(
            select(Invoice)
            .join(Document, Document.id == Invoice.document_id)
            .where(Document.file_id == file_id)
            .order_by(Document.page_from, Invoice.id)
        )
    ).scalars()
    invs = list(rows)
    amounts: dict[UUID, list[Decimal]] = defaultdict(list)
    lines = await s.execute(
        select(LineItem.invoice_id, LineItem.amount)
        .where(LineItem.invoice_id.in_([i.id for i in invs]))
        .order_by(LineItem.invoice_id, LineItem.position)
    )
    for iid, amount in lines:
        # A line without an amount still counts as a line; it adds nothing to the sum.
        amounts[iid].append(amount if amount is not None else Decimal(0))
    return [
        Inv(
            id=i.id,
            number=i.invoice_number,
            supplier=i.supplier_name,
            total=i.total,
            subtotal=i.subtotal,
            tax=i.tax,
            invoice_date=i.invoice_date,
            currency=i.currency,
            line_amounts=amounts[i.id],
        )
        for i in invs
    ]


async def _detail(s: AsyncSession, rec_id: UUID) -> ReconciliationDetail:
    rec = await s.get(Reconciliation, rec_id)
    if rec is None:
        raise HTTPException(404, "not_found")
    rows = await s.scalars(
        select(ReconciliationItem)
        .where(ReconciliationItem.reconciliation_id == rec_id)
        .order_by(ReconciliationItem.id)  # uuidv7: insertion order, i.e. reconcile()'s order
    )
    items = [
        ItemOut(
            left_id=r.left_invoice_id,
            right_id=r.right_invoice_id,
            outcome=r.outcome,
            diffs=(r.diffs or {}).get("diffs", {}),
            notes=(r.diffs or {}).get("notes", []),
        )
        for r in rows
    ]
    summary = Summary()
    for it in items:
        setattr(summary, it.outcome, getattr(summary, it.outcome) + 1)
    return ReconciliationDetail(
        id=rec.id,
        left_file_id=rec.left_file_id,
        right_file_id=rec.right_file_id,
        created_at=rec.created_at,
        summary=summary,
        items=items,
    )


@router.post(
    "",
    status_code=201,
    description="409 not_completed unless both files finished; 422 for the same file twice.",
)
async def create_reconciliation(
    body: ReconcileBody, _: Annotated[Me, Depends(require_role("reviewer"))]
) -> ReconciliationDetail:
    if body.left_file_id == body.right_file_id:
        raise HTTPException(422, {"code": "invalid_request", "detail": "right_file_id"})
    async with session_scope() as s:
        # FOR SHARE: an erasure (FOR UPDATE) waits until this snapshot is stored, or runs first.
        rows = await s.execute(
            select(File.id, File.status)
            .where(File.id.in_([body.left_file_id, body.right_file_id]), File.deleted_at.is_(None))
            .with_for_update(read=True)
        )
        status = {fid: st for fid, st in rows}
        if body.left_file_id not in status or body.right_file_id not in status:
            raise HTTPException(404, "not_found")
        if any(v not in FINISHED for v in status.values()):
            raise HTTPException(409, "not_completed")
        left = await _invoices(s, body.left_file_id)
        right = await _invoices(s, body.right_file_id)
        rec = Reconciliation(left_file_id=body.left_file_id, right_file_id=body.right_file_id)
        s.add(rec)
        await s.flush()
        # Inserted in reconcile()'s order, so the uuidv7 ids keep it.
        s.add_all(
            ReconciliationItem(
                reconciliation_id=rec.id,
                left_invoice_id=it.left_id,
                right_invoice_id=it.right_id,
                outcome=it.outcome,
                diffs={"diffs": it.diffs, "notes": it.notes},
            )
            for it in reconcile(left, right)
        )
        rec_id = rec.id
    async with session_scope() as s:
        return await _detail(s, rec_id)


@router.get("")
async def list_reconciliations(
    _: Annotated[Me, Depends(require_role("viewer"))],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ReconciliationList:
    counts = {
        o: func.count().filter(ReconciliationItem.outcome == o).label(o)
        for o in ("match", "mismatch", "missing_left", "missing_right")
    }
    q = (
        select(Reconciliation, *counts.values())
        .outerjoin(ReconciliationItem, ReconciliationItem.reconciliation_id == Reconciliation.id)
        .group_by(Reconciliation.id)
        .order_by(Reconciliation.created_at.desc(), Reconciliation.id.desc())
        .limit(limit)
        .offset(offset)
    )
    async with session_scope() as s:
        rows = (await s.execute(q)).all()
        total = await s.scalar(select(func.count()).select_from(Reconciliation))
    return ReconciliationList(
        items=[
            ReconciliationOut(
                id=r[0].id,
                left_file_id=r[0].left_file_id,
                right_file_id=r[0].right_file_id,
                created_at=r[0].created_at,
                summary=Summary(**{o: getattr(r, o) for o in counts}),
            )
            for r in rows
        ],
        total=total or 0,
    )


@router.get("/{rec_id}")
async def get_reconciliation(
    rec_id: UUID, _: Annotated[Me, Depends(require_role("viewer"))]
) -> ReconciliationDetail:
    async with session_scope() as s:
        return await _detail(s, rec_id)
