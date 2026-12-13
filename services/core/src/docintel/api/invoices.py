"""Invoices and review (spec §12, contracts §8, ruling R45).

GET list/detail/history (viewer); PATCH, approve, reject (reviewer, `If-Match: <version>`).
Money travels as decimal strings. A correction writes one `corrections` row per changed value,
marks the field `source: "human"` with confidence 1.0 (evidence kept), and re-validates inside
the same transaction as the compare-and-swap update (contracts §2):
lock_duplicate_key -> UPDATE ... WHERE version = :v -> validate + find_duplicates -> commit,
then re-indexes. Any applied correction sends the invoice back to `needs_review`.
"""

import copy
import ipaddress
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    exists,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from docintel.auth import ratelimit
from docintel.auth.audit import audit
from docintel.auth.deps import Me, client_ip, require_role
from docintel.db.models import (
    AuditLog,
    Correction,
    Document,
    ExtractionRun,
    Invoice,
    LineItem,
    Page,
    User,
    ValidationIssue,
)
from docintel.db.session import session_scope
from docintel.money import to_wire
from docintel.pipeline.ground import (
    _ISO4217,  # pyright: ignore[reportPrivateUsage]
    normalize_number,
    normalize_supplier,
)
from docintel.search.embed import index_invoice
from docintel.validation import review
from docintel.validation.rules import (
    InvoiceValues,
    Issue,
    LineValues,
    find_duplicates,
    is_sheet,
    lock_duplicate_key,
    needs_review,
    validate,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/invoices", tags=["invoices"])
# Shared with the pipeline's persist stage (validation/review.py); the old names stay importable.
DUPLICATE_CODES = review.DUPLICATE_CODES
_Key = review.Key
_counterparts = review.counterparts
_related_keys = review.related_keys
_recheck_duplicates = review.recheck_duplicates
_line_position = review.line_position
validation_meta = review.validation_meta
viewer = require_role("viewer")
reviewer = require_role("reviewer")

ReviewStatus = Literal["auto_approved", "needs_review", "approved", "rejected"]
FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
MONEY = frozenset({"subtotal", "tax", "total", "quantity", "unit_price", "amount"})
LINE_COLS = ("description", "quantity", "unit_price", "amount")
# Issues only the pipeline can raise; a PATCH keeps the open ones as they are, with their
# details (an instruction-text warning's line_ids) and messages (m2).
PIPELINE_CODES = (
    "uncertain_split",
    "low_quality_scan",
    "suspicious_content",
    "doc_type_changed",
)
TEXT_MAX = 500
# A review decision's reason, stored as a correction row (see _decide); never a field change.
REASON_PATH = "review_reason"
DECISION_ACTIONS = ("invoice.approve", "invoice.reject", "invoice.correct")
_MONEY = re.compile(r"-?\d{1,14}(\.\d{1,4})?")  # fits NUMERIC(18,4)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


# --- wire values (pure) ---------------------------------------------------------------------


def _cost(v: Any) -> str | None:
    """usage.cost_usd as stored (a decimal string) in the money wire format; junk is null."""
    try:
        return None if v is None else to_wire(Decimal(str(v)))
    except (InvalidOperation, ValueError):
        return None


def wire(v: Any) -> str | None:
    """A stored value as the API (and the corrections table) writes it."""
    if v is None:
        return None
    if isinstance(v, Decimal):
        return to_wire(v)
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _invalid(where: str) -> HTTPException:
    # Only the field name goes back, never the submitted value.
    return HTTPException(422, {"code": "invalid_value", "detail": where})


def parse_value(name: str, raw: str | None, where: str | None = None) -> Any:
    """A submitted string as the column's type; 422 invalid_value (detail: field) otherwise."""
    where = where or name
    if raw is None:
        return None
    s = raw.strip()
    if name in MONEY:
        if not _MONEY.fullmatch(s):
            raise _invalid(where)
        return Decimal(s)
    if name == "invoice_date":
        try:
            if not _DATE.fullmatch(s):
                raise ValueError
            return date.fromisoformat(s)
        except ValueError:
            raise _invalid(where) from None
    if name == "currency":
        if s.upper() not in _ISO4217:
            raise _invalid(where)
        return s.upper()
    if len(s) > TEXT_MAX or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise _invalid(where)
    return s or None


def if_match(header: str | None) -> int:
    """`If-Match: 3`, `"3"` or `W/"3"`; anything else is a missing precondition (428)."""
    v = (header or "").strip().removeprefix("W/").strip('"')
    if not (v.isascii() and v.isdigit() and len(v) < 10):
        raise HTTPException(428, "precondition_required")
    return int(v)


# --- response shapes (contracts §8) ---------------------------------------------------------


class IssueCounts(BaseModel):
    error: int
    warning: int
    info: int


class InvoiceSummary(BaseModel):
    id: UUID
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    total: str | None
    currency: str | None
    review_status: ReviewStatus
    needs_review: bool
    issue_counts: IssueCounts
    file_id: UUID
    created_at: datetime
    version: int  # contracts §9: list rows can be approved with If-Match


class InvoiceList(BaseModel):
    items: list[InvoiceSummary]
    total: int


class FieldMeta(BaseModel):
    confidence: float = 0.0
    source: Literal["model", "human", "sheet"] = "model"
    evidence: list[dict[str, Any]] = []
    raw_text: str | None = None
    signals: dict[str, Any] = {}
    rejected: dict[str, Any] | None = None
    notes: list[str] = []


class IssueOut(BaseModel):
    id: UUID
    code: str
    severity: Literal["error", "warning", "info"]
    field: str | None
    message: str
    details: dict[str, Any]
    resolved_at: datetime | None


class LineItemOut(BaseModel):
    position: int
    description: str | None
    quantity: str | None
    unit_price: str | None
    amount: str | None
    meta: dict[str, Any]  # {evidence, notes, confidence?, source?}


class DocumentRef(BaseModel):
    id: UUID
    file_id: UUID
    page_from: int
    page_to: int
    doc_type: str | None


class PageRef(BaseModel):
    page_no: int
    width: int | None
    height: int | None
    source: str  # text_layer | ocr | sheet
    engine: str | None  # the OCR engine for source "ocr", else null


class InvoiceDetail(InvoiceSummary):
    customer_name: str | None
    subtotal: str | None
    tax: str | None
    line_items: list[LineItemOut]
    field_meta: dict[str, FieldMeta]
    issues: list[IssueOut]
    document: DocumentRef
    pages: list[PageRef]
    review_threshold: float


class CorrectionOut(BaseModel):
    field_path: str
    old_value: str | None
    new_value: str | None
    user_email: str | None
    created_at: datetime


class Usage(BaseModel):
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: str | None
    latency_ms: int | None


class RunOut(BaseModel):
    id: UUID
    provider: str
    model: str
    prompt_version: str
    schema_version: int
    created_at: datetime
    usage: Usage


class DecisionOut(BaseModel):
    action: Literal["approve", "reject", "correct"]
    user_email: str | None
    created_at: datetime
    reason: str | None


class History(BaseModel):
    corrections: list[CorrectionOut]
    runs: list[RunOut]
    decisions: list[DecisionOut]


class DecisionBody(BaseModel):
    reason: str | None = Field(None, max_length=TEXT_MAX)


class LineIn(BaseModel):
    position: int = Field(ge=1, le=100_000)
    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None
    # `meta` and anything else a client echoes back is ignored: evidence is server-owned.


class PatchBody(BaseModel):
    fields: dict[str, str | None] = {}
    line_items: list[LineIn] | None = Field(None, max_length=2000)
    # contracts §9: header fields whose value is right as read (a correction row old == new)
    confirm: list[str] = Field([], max_length=len(FIELDS))


# --- reads ----------------------------------------------------------------------------------


def _open_count(severity: str) -> Any:
    return (
        select(func.count())
        .where(
            ValidationIssue.invoice_id == Invoice.id,
            ValidationIssue.severity == severity,
            ValidationIssue.resolved_at.is_(None),
        )
        .scalar_subquery()
        .label(severity)
    )


_SUMMARY = (
    Invoice.id,
    Invoice.invoice_number,
    Invoice.invoice_date,
    Invoice.supplier_name,
    Invoice.total,
    Invoice.currency,
    Invoice.review_status,
    Invoice.needs_review,
    Invoice.version,
    Document.file_id,
    Invoice.created_at,
    _open_count("error"),
    _open_count("warning"),
    _open_count("info"),
)


def _summary(r: Any) -> dict[str, Any]:
    d = dict(r._mapping)
    d["issue_counts"] = {k: d.pop(k) for k in ("error", "warning", "info")}
    d["total"] = to_wire(d["total"])
    return d


@router.get("")
async def list_invoices(
    _: Annotated[Me, Depends(viewer)],
    file_id: UUID | None = None,
    needs_review: bool | None = None,
    review_status: ReviewStatus | None = None,
    supplier: Annotated[str | None, Query(max_length=300)] = None,
    date_from: date | None = None,
    date_to: date | None = None,
    issue_code: Annotated[str | None, Query(max_length=64)] = None,
    sort: Literal["queue"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvoiceList:
    """Order: the review queue (needs_review first, then oldest first; contracts §9) with
    `needs_review=true` or `sort=queue`; document order (page_from, then id) with `file_id`;
    otherwise newest first. `supplier` matches the normalized supplier name as a substring;
    `issue_code` keeps invoices with an open issue of that code."""
    f: list[ColumnElement[bool]] = []
    if file_id is not None:
        f.append(Document.file_id == file_id)
    if needs_review is not None:
        f.append(Invoice.needs_review.is_(needs_review))
    if review_status is not None:
        f.append(Invoice.review_status == review_status)
    if supplier and (norm := normalize_supplier(supplier)):
        f.append(Invoice.supplier_norm.contains(norm, autoescape=True))
    if date_from is not None:
        f.append(Invoice.invoice_date >= date_from)
    if date_to is not None:
        f.append(Invoice.invoice_date <= date_to)
    if issue_code is not None:
        f.append(
            exists().where(
                ValidationIssue.invoice_id == Invoice.id,
                ValidationIssue.code == issue_code,
                ValidationIssue.resolved_at.is_(None),
            )
        )
    order: tuple[Any, ...]
    if sort == "queue" or needs_review:
        order = (Invoice.needs_review.desc(), Invoice.created_at, Invoice.id)
    elif file_id is not None:
        order = (Document.page_from, Invoice.id)
    else:
        order = (Invoice.created_at.desc(), Invoice.id.desc())
    joined = select(*_SUMMARY).join(Document, Document.id == Invoice.document_id).where(*f)
    async with session_scope() as s:
        rows = await s.execute(joined.order_by(*order).limit(limit).offset(offset))
        total = await s.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(Document, Document.id == Invoice.document_id)
            .where(*f)
        )
    return InvoiceList(items=[InvoiceSummary(**_summary(r)) for r in rows], total=total or 0)


async def _detail(s: AsyncSession, invoice_id: UUID, threshold: float) -> InvoiceDetail:
    row = (
        await s.execute(
            select(*_SUMMARY, Invoice.customer_name, Invoice.subtotal, Invoice.tax)
            .add_columns(Invoice.field_meta, Document)
            .join(Document, Document.id == Invoice.document_id)
            .where(Invoice.id == invoice_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "not_found")
    d = _summary(row)
    doc: Document = d.pop("Document")
    lines = await s.scalars(
        select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.position)
    )
    issues = await s.scalars(
        select(ValidationIssue)
        .where(ValidationIssue.invoice_id == invoice_id)
        .order_by(ValidationIssue.created_at, ValidationIssue.id)
    )
    pages = await s.execute(
        select(Page.page_no, Page.width, Page.height, Page.source, Page.engine)
        .where(Page.file_id == doc.file_id, Page.page_no.between(doc.page_from, doc.page_to))
        .order_by(Page.page_no)
    )
    return InvoiceDetail(
        **d
        | {
            "subtotal": to_wire(d["subtotal"]),
            "tax": to_wire(d["tax"]),
            # Only the eight fields (contracts §8 FieldName). Internal keys such as the line-items
            # human marker or a doc_type_changed note stay server-side (fix round 2).
            "field_meta": {k: v for k, v in (d["field_meta"] or {}).items() if k in FIELDS},
            "line_items": [
                {
                    "position": ln.position,
                    "description": ln.description,
                    **{c: to_wire(getattr(ln, c)) for c in ("quantity", "unit_price", "amount")},
                    "meta": ln.meta or {},
                }
                for ln in lines
            ],
            "issues": [
                {
                    "id": i.id,
                    "code": i.code,
                    "severity": i.severity,
                    "field": i.field,
                    "message": i.message,
                    "details": i.details or {},
                    "resolved_at": i.resolved_at,
                }
                for i in issues
            ],
            "document": {
                "id": doc.id,
                "file_id": doc.file_id,
                "page_from": doc.page_from,
                "page_to": doc.page_to,
                "doc_type": doc.doc_type,
            },
            "pages": [dict(p._mapping) for p in pages],
            "review_threshold": threshold,
        }
    )


def _audit_row(me: Me, action: str, invoice_id: UUID, request: Request) -> AuditLog:
    """An audit row to add inside the caller's transaction, so the decision and its actor
    commit together. IP normalised as auth.audit.audit does."""
    ip: str | None = client_ip(request)
    try:
        ip = str(ipaddress.ip_address(ip)) if ip else None
    except ValueError:
        ip = None
    return AuditLog(
        user_id=me.id, action=action, object_type="invoice", object_id=invoice_id, ip=ip
    )


VIEW_AUDIT_WINDOW_S = 600  # spec §14: views are audited, at most once per user+invoice per window


def _threshold(request: Request) -> float:
    return float(request.app.state.settings.REVIEW_THRESHOLD)


@router.get("/{invoice_id}")
async def get_invoice(
    invoice_id: UUID, request: Request, me: Annotated[Me, Depends(viewer)]
) -> InvoiceDetail:
    async with session_scope() as s:
        out = await _detail(s, invoice_id, _threshold(request))
    # Deduped through rate_counters: the first hit in a fixed 10-minute window is recorded.
    if await ratelimit.hit(f"view:{me.id}:{invoice_id}", 1, VIEW_AUDIT_WINDOW_S):
        await audit(me.id, "invoice.view", "invoice", invoice_id, client_ip(request))
    return out


@router.get("/{invoice_id}/history", description="Corrections and extraction runs, newest first.")
async def get_history(invoice_id: UUID, _: Annotated[Me, Depends(viewer)]) -> History:
    async with session_scope() as s:
        doc_id = await s.scalar(select(Invoice.document_id).where(Invoice.id == invoice_id))
        if doc_id is None:
            raise HTTPException(404, "not_found")
        corrections = await s.execute(
            select(
                Correction.field_path,
                Correction.old_value,
                Correction.new_value,
                User.email.label("user_email"),
                Correction.created_at,
            )
            .outerjoin(User, User.id == Correction.user_id)
            .where(Correction.invoice_id == invoice_id, Correction.field_path != REASON_PATH)
            .order_by(Correction.created_at.desc(), Correction.id.desc())
        )
        # A reason is the REASON_PATH correction row written in the decision's transaction, so
        # it shares the audit row's now(). ponytail: audit_log has no object_id index; add one
        # when history reads slow down (the table grows with every invoice view).
        reason = aliased(Correction)
        decisions = await s.execute(
            select(
                AuditLog.action,
                User.email.label("user_email"),
                AuditLog.at.label("created_at"),
                reason.new_value.label("reason"),
            )
            .outerjoin(User, User.id == AuditLog.user_id)
            .outerjoin(
                reason,
                and_(
                    reason.invoice_id == AuditLog.object_id,
                    reason.field_path == REASON_PATH,
                    reason.created_at == AuditLog.at,
                ),
            )
            .where(AuditLog.object_id == invoice_id, AuditLog.action.in_(DECISION_ACTIONS))
            .order_by(AuditLog.at.desc(), AuditLog.id.desc())
        )
        runs = await s.scalars(
            select(ExtractionRun)
            .where(ExtractionRun.document_id == doc_id)
            .order_by(ExtractionRun.created_at.desc(), ExtractionRun.id.desc())
        )
        out_runs = []
        for r in runs:
            u = r.usage or {}
            cost = u.get("cost_usd")
            out_runs.append(
                RunOut(
                    id=r.id,
                    provider=r.provider,
                    model=r.model,
                    prompt_version=r.prompt_version,
                    schema_version=r.schema_version,
                    created_at=r.created_at,
                    usage=Usage(
                        input_tokens=u.get("input_tokens"),
                        output_tokens=u.get("output_tokens"),
                        cost_usd=_cost(cost),
                        latency_ms=u.get("latency_ms"),
                    ),
                )
            )
    return History(
        corrections=[CorrectionOut(**dict(c._mapping)) for c in corrections],
        runs=out_runs,
        decisions=[
            DecisionOut(
                action=d.action.removeprefix("invoice."),
                user_email=d.user_email,
                created_at=d.created_at,
                reason=d.reason,
            )
            for d in decisions
        ],
    )


# --- corrections ----------------------------------------------------------------------------


def _human(meta: dict[str, Any] | None) -> dict[str, Any]:
    base: dict[str, Any] = {
        "evidence": [],
        "raw_text": None,
        "signals": {},
        "rejected": None,
        "notes": [],
    }
    return base | (meta or {}) | {"source": "human", "confidence": 1.0}


@router.patch(
    "/{invoice_id}",
    description=(
        "Correct values (strings; null clears; a blank text value such as supplier_name '' "
        "also clears). Requires `If-Match: <version>`. `line_items`, when present, is a "
        "whole-list replace keyed by `position`: lines omitted are deleted (recorded as "
        "corrections), an all-null new line is 422 invalid_value (detail line_items). "
        "Duplicates are re-checked on this invoice and on the invoices sharing its old or "
        "new key (ruling R47); those counterparts get a new version."
    ),
)
async def patch_invoice(
    invoice_id: UUID,
    body: PatchBody,
    request: Request,
    me: Annotated[Me, Depends(reviewer)],
    if_match_header: Annotated[str | None, Header(alias="If-Match")] = None,
) -> InvoiceDetail:
    threshold = _threshold(request)
    async with session_scope() as s:
        inv = await s.get(Invoice, invoice_id)
        if inv is None:
            raise HTTPException(404, "not_found")
        version = if_match(if_match_header)
        if inv.version != version:
            raise HTTPException(409, "version_conflict")
        stored = await s.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.position)
        )
        changes = _diff(inv, [_line_dict(ln) for ln in stored], body)
        values, meta, changed = changes.values, changes.meta, changes.paths
        merged = {f: values.get(f, getattr(inv, f)) for f in FIELDS}
        sn = normalize_supplier(merged["supplier_name"] or "") or None
        nn = normalize_number(merged["invoice_number"] or "") or None
        before = _Key(inv.supplier_norm, inv.number_norm, inv.total, inv.invoice_date)
        after = _Key(sn, nn, merged["total"], merged["invoice_date"])

        # Old and new keys plus the near-duplicate candidates' keys, in sorted order, so two
        # corrections that swap keys cannot deadlock (contracts §2, R47).
        for key in sorted(await _related_keys(s, invoice_id, before, after)):
            await lock_duplicate_key(s, *key)
        cas = await s.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id, Invoice.version == version)
            .values(
                **values, supplier_norm=sn, number_norm=nn, field_meta=meta, version=version + 1
            )
            .execution_options(synchronize_session=False)
        )
        if cas.rowcount != 1:  # type: ignore[attr-defined]
            raise HTTPException(409, "version_conflict")

        lines = changes.old_lines
        if changes.new_lines is not None:
            lines = changes.new_lines
            await s.execute(delete(LineItem).where(LineItem.invoice_id == invoice_id))
            if lines:
                await s.execute(
                    insert(LineItem), [{"invoice_id": invoice_id, **ln} for ln in lines]
                )
        s.add_all(
            Correction(invoice_id=invoice_id, field_path=p, old_value=o, new_value=n, user_id=me.id)
            for p, o, n in changed
        )
        if changed:
            s.add(_audit_row(me, "invoice.correct", invoice_id, request))

        kept = [
            Issue(
                code=i.code,
                severity=i.severity,
                field=i.field,
                message=i.message,
                details=i.details or {},
            )
            for i in await s.scalars(
                select(ValidationIssue).where(
                    ValidationIssue.invoice_id == invoice_id,
                    ValidationIssue.resolved_at.is_(None),
                    ValidationIssue.code.in_(PIPELINE_CODES),
                )
            )
        ]
        issues = validate(
            InvoiceValues(**merged),
            [
                LineValues(**{c: ln[c] for c in ("quantity", "unit_price", "amount")})
                for ln in lines
            ],
            validation_meta(meta),
            doc_type=inv.document_type or "invoice",
            today=date.today(),
            threshold=threshold,
        )
        issues = [*(_line_position(i, lines) for i in issues), *kept]
        await s.flush()
        issues += await find_duplicates(s, invoice_id)
        await s.execute(
            delete(ValidationIssue).where(
                ValidationIssue.invoice_id == invoice_id, ValidationIssue.resolved_at.is_(None)
            )
        )
        s.add_all(ValidationIssue(invoice_id=invoice_id, **i.model_dump()) for i in issues)
        status = {"needs_review": needs_review(issues)}
        # A value change reopens the invoice; a confirmation alone (old == new) never reverses
        # a decision (fix round 1 ruling).
        if any(old != new for _, old, new in changed):
            status["review_status"] = "needs_review"  # type: ignore[assignment]
        await s.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id)
            .values(**status)
            .execution_options(synchronize_session=False)
        )
        await s.flush()
        sheet = await is_sheet(s, invoice_id)  # R57: duplicates within one source class
        for other in await _counterparts(s, invoice_id, before, after, sheet=sheet):
            await _recheck_duplicates(s, other)
    if changed:
        try:
            await index_invoice(invoice_id)
        except Exception as e:  # the correction stands; search catches up on the next index
            log.warning(
                "re-index failed", extra={"invoice_id": str(invoice_id), "error": type(e).__name__}
            )
    async with session_scope() as s:
        return await _detail(s, invoice_id, threshold)


@dataclass
class _Changes:
    meta: dict[str, Any]
    old_lines: list[dict[str, Any]]
    values: dict[str, Any] = field(default_factory=dict)
    paths: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    new_lines: list[dict[str, Any]] | None = None  # None: line items untouched


def _line_dict(ln: LineItem) -> dict[str, Any]:
    return {
        "position": ln.position,
        **{c: getattr(ln, c) for c in LINE_COLS},
        "meta": ln.meta or {},
    }


def _parsed(name: str, raw: str | None, stored: Any, where: str) -> Any:
    """A value echoed back exactly as served is the stored value, unparsed: extracted text the
    input rules would refuse (a newline, > 500 chars) must not block edits elsewhere."""
    return stored if raw == wire(stored) else parse_value(name, raw, where)


def _diff(inv: Invoice, old_lines: list[dict[str, Any]], body: PatchBody) -> _Changes:
    """Parse and diff against the stored values. Raises 422 before anything is written.
    Every data change yields at least one path, so `paths` empty means nothing changed."""
    out = _Changes(meta=copy.deepcopy(inv.field_meta or {}), old_lines=old_lines)
    for name, raw in body.fields.items():
        if name not in FIELDS:
            raise _invalid("fields")
        old = getattr(inv, name)
        new = _parsed(name, raw, old, name)
        if new != old:
            out.values[name] = new
            out.meta[name] = _human(out.meta.get(name))
            out.paths.append((name, wire(old), wire(new)))
    # Confirmations: header fields only (line items raise no confidence issues). A field
    # changed above, or already set by a person, needs no confirmation row.
    if any(name not in FIELDS for name in body.confirm):
        raise _invalid("confirm")
    for name in dict.fromkeys(body.confirm):
        if name in out.values or (out.meta.get(name) or {}).get("source") == "human":
            continue
        out.meta[name] = _human(out.meta.get(name))
        value = wire(getattr(inv, name))
        out.paths.append((name, value, value))
    if body.line_items is None:
        return out
    if len({ln.position for ln in body.line_items}) != len(body.line_items):
        raise _invalid("line_items")
    old = {ln["position"]: ln for ln in out.old_lines}
    new_lines = []
    for item in sorted(body.line_items, key=lambda x: x.position):
        pos = item.position
        before = old.get(pos)
        vals = {
            c: _parsed(c, getattr(item, c), before[c] if before else None, f"line_items[{pos}].{c}")
            for c in LINE_COLS
        }
        if before is None and all(v is None for v in vals.values()):
            raise _invalid("line_items")  # an empty new line carries no value to record
        diffs = [c for c in LINE_COLS if vals[c] != (before[c] if before else None)]
        out.paths += [
            (f"line_items[{pos}].{c}", wire(before[c] if before else None), wire(vals[c]))
            for c in diffs
        ]
        meta = dict(before["meta"]) if before else {"evidence": [], "notes": []}
        if diffs:
            meta |= {"source": "human", "confidence": 1.0}
        new_lines.append({"position": pos, **vals, "meta": meta})
    kept = {ln["position"] for ln in new_lines}
    for pos, before in old.items():
        if pos in kept:
            continue
        removed = [
            (f"line_items[{pos}].{c}", wire(before[c]), None)
            for c in LINE_COLS
            if before[c] is not None
        ]
        out.paths += removed or [(f"line_items[{pos}]", "row", None)]
    if any(p.startswith("line_items[") for p, _, _ in out.paths):
        out.new_lines = new_lines
        # The list as a whole is now a reviewer's (deletions included): a re-extraction keeps it.
        out.meta["line_items"] = _human(out.meta.get("line_items"))
    return out


# --- decisions ------------------------------------------------------------------------------


async def _decide(
    invoice_id: UUID,
    decision: Literal["approved", "rejected"],
    request: Request,
    me: Me,
    header: str | None,
    body: DecisionBody | None,
) -> InvoiceDetail:
    threshold = _threshold(request)
    async with session_scope() as s:
        current = await s.scalar(select(Invoice.version).where(Invoice.id == invoice_id))
        if current is None:
            raise HTTPException(404, "not_found")
        version = if_match(header)
        if current != version:
            raise HTTPException(409, "version_conflict")
        if decision == "approved" and await s.scalar(
            select(
                exists().where(
                    ValidationIssue.invoice_id == invoice_id,
                    ValidationIssue.severity == "error",
                    ValidationIssue.resolved_at.is_(None),
                )
            )
        ):
            raise HTTPException(409, "open_errors")
        # CAS: a correction committed since the checks above bumped the version -> 409.
        cas = await s.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id, Invoice.version == version)
            .values(review_status=decision, version=version + 1)
        )
        if cas.rowcount != 1:  # type: ignore[attr-defined]
            raise HTTPException(409, "version_conflict")
        action = "invoice.approve" if decision == "approved" else "invoice.reject"
        s.add(_audit_row(me, action, invoice_id, request))
        if reason := ((body.reason if body else None) or "").strip():
            # Free text never goes into audit_log (IDs only); erase_corrections removes it.
            s.add(
                Correction(
                    invoice_id=invoice_id,
                    field_path=REASON_PATH,
                    old_value=None,
                    new_value=reason,
                    user_id=me.id,
                )
            )
    async with session_scope() as s:
        return await _detail(s, invoice_id, threshold)


@router.post(
    "/{invoice_id}/approve",
    description="409 open_errors while an error is open. Optional body {reason} (<= 500).",
)
async def approve(
    invoice_id: UUID,
    request: Request,
    me: Annotated[Me, Depends(reviewer)],
    if_match_header: Annotated[str | None, Header(alias="If-Match")] = None,
    body: DecisionBody | None = None,
) -> InvoiceDetail:
    return await _decide(invoice_id, "approved", request, me, if_match_header, body)


@router.post("/{invoice_id}/reject", description="Optional body {reason} (<= 500 chars).")
async def reject(
    invoice_id: UUID,
    request: Request,
    me: Annotated[Me, Depends(reviewer)],
    if_match_header: Annotated[str | None, Header(alias="If-Match")] = None,
    body: DecisionBody | None = None,
) -> InvoiceDetail:
    return await _decide(invoice_id, "rejected", request, me, if_match_header, body)
