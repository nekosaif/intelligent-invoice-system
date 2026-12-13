"""ORM models, one per table in spec §11.

Migration 0001 is the DDL of record (CHECK constraints, the updated_at trigger and grants live
only there); tests/integration/test_schema.py checks that tables, columns, types, foreign keys,
unique constraints and indexes here match the migrated database.

Append-only tables (`corrections`, `audit_log`) hold bare IDs without foreign keys: a
referential action would run as the table owner and bypass the app role's missing
UPDATE/DELETE. audit_log rows (IDs only) outlive erasure; corrections hold field values, so
erasure removes them afterwards through `erase_corrections` (ruling R36).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    DateTime,
    FetchedValue,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PK = Annotated[uuid.UUID, mapped_column(primary_key=True, server_default=text("uuidv7()"))]
Created = Annotated[datetime, mapped_column(server_default=func.now())]
Json = Annotated[Any, mapped_column(JSONB)]
Money = Annotated[Decimal | None, mapped_column(Numeric(18, 4))]


def _fk(target: str, ondelete: str | None = "CASCADE") -> ForeignKey:
    return ForeignKey(target, ondelete=ondelete)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), str: Text}  # noqa: RUF012


class User(Base):
    __tablename__ = "users"
    __table_args__ = (Index("ix_users_email_lower", text("lower(email)"), unique=True),)
    id: Mapped[PK]
    email: Mapped[str]  # unique case-insensitively (ix_users_email_lower)
    password_hash: Mapped[str | None]
    role: Mapped[str]  # viewer | reviewer | admin
    external_subject: Mapped[str | None] = mapped_column(unique=True)
    disabled_at: Mapped[datetime | None]
    created_at: Mapped[Created]


class AuthSession(Base):
    __tablename__ = "sessions"
    id: Mapped[PK]
    token_sha256: Mapped[str] = mapped_column(unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_fk("users.id"), index=True)
    expires_at: Mapped[datetime]
    created_at: Mapped[Created]


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[PK]
    key_sha256: Mapped[str] = mapped_column(unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_fk("users.id"), index=True)
    name: Mapped[str]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[Created]


class File(Base):
    __tablename__ = "files"
    __table_args__ = (
        # contracts §2: one live row per hash; INSERT ... ON CONFLICT (sha256)
        # WHERE deleted_at IS NULL resolves concurrent duplicate uploads.
        Index(
            "ix_files_sha256", "sha256", unique=True, postgresql_where=text("deleted_at IS NULL")
        ),
    )
    id: Mapped[PK]
    # hex; NULL only on erased rows (migration 0002), which no reader loads, so typed str
    sha256: Mapped[str] = mapped_column(nullable=True)
    original_name: Mapped[str]
    kind: Mapped[str | None]  # pdf | image | xlsx | xls | csv; null until inspected
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    blob_prefix: Mapped[str]
    wrapped_dek: Mapped[bytes | None] = mapped_column(LargeBinary)  # nulled on erasure
    status: Mapped[str] = mapped_column(server_default="uploaded")
    error_code: Mapped[str | None]
    page_count: Mapped[int | None]
    run_no: Mapped[int] = mapped_column(server_default="1")
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(_fk("users.id", "SET NULL"), index=True)
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[Created]
    updated_at: Mapped[Created] = mapped_column(server_onupdate=FetchedValue())  # by trigger


class Page(Base):
    __tablename__ = "pages"
    __table_args__ = (UniqueConstraint("file_id", "page_no"),)
    id: Mapped[PK]
    file_id: Mapped[uuid.UUID] = mapped_column(_fk("files.id"))
    page_no: Mapped[int]
    source: Mapped[str]  # text_layer | ocr | sheet
    engine: Mapped[str | None]
    image_key: Mapped[str | None]
    width: Mapped[int | None]
    height: Mapped[int | None]
    lines: Mapped[Json | None]
    quality: Mapped[Json | None]
    mean_conf: Mapped[float | None]
    created_at: Mapped[Created]


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[PK]
    file_id: Mapped[uuid.UUID] = mapped_column(_fk("files.id"), index=True)
    page_from: Mapped[int]
    page_to: Mapped[int]
    doc_type: Mapped[str | None]
    boundaries: Mapped[Json | None]
    status: Mapped[str] = mapped_column(server_default="pending")
    error_code: Mapped[str | None]
    uncertain_split: Mapped[bool] = mapped_column(server_default="false")
    created_at: Mapped[Created]


class ExtractionRun(Base):
    __tablename__ = "extraction_runs"
    id: Mapped[PK]
    # NULL: a call that belongs to no document (a smart-search parse, migration 0003)
    document_id: Mapped[uuid.UUID | None] = mapped_column(_fk("documents.id"), index=True)
    provider: Mapped[str]
    model: Mapped[str]
    prompt_version: Mapped[str]
    schema_version: Mapped[int]
    raw_output: Mapped[Json | None]
    usage: Mapped[Json | None]
    status: Mapped[str]
    created_at: Mapped[Created]


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        Index(
            "ix_invoices_bm25",
            "search_text",
            postgresql_using="bm25",
            postgresql_with={"text_config": "'english'"},
        ),
        Index(
            "ix_invoices_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "halfvec_cosine_ops"},
        ),
        Index(
            "ix_invoices_number_trgm",
            "number_norm",
            postgresql_using="gin",
            postgresql_ops={"number_norm": "gin_trgm_ops"},
        ),
        Index(
            "ix_invoices_supplier_trgm",
            "supplier_norm",
            postgresql_using="gin",
            postgresql_ops={"supplier_norm": "gin_trgm_ops"},
        ),
        Index("ix_invoices_invoice_date", "invoice_date"),
        Index("ix_invoices_total", "total"),
    )
    id: Mapped[PK]
    document_id: Mapped[uuid.UUID] = mapped_column(_fk("documents.id"), unique=True)
    # The nine extracted fields (spec §7.1).
    document_type: Mapped[str | None]  # invoice | receipt | credit_note | other
    invoice_number: Mapped[str | None]
    invoice_date: Mapped[date | None]
    supplier_name: Mapped[str | None]
    customer_name: Mapped[str | None]
    subtotal: Mapped[Money]
    tax: Mapped[Money]
    total: Mapped[Money]
    currency: Mapped[str | None]
    supplier_norm: Mapped[str | None]
    number_norm: Mapped[str | None]
    field_meta: Mapped[Json] = mapped_column(server_default=text("'{}'::jsonb"))
    review_status: Mapped[str] = mapped_column(server_default="needs_review")
    needs_review: Mapped[bool] = mapped_column(server_default="true")
    version: Mapped[int] = mapped_column(server_default="1")  # compare-and-swap (contracts §2)
    search_text: Mapped[str | None]
    embedding: Mapped[Any] = mapped_column(HALFVEC(1024), nullable=True)
    embedding_model: Mapped[str | None]
    created_at: Mapped[Created]


class LineItem(Base):
    __tablename__ = "line_items"
    __table_args__ = (UniqueConstraint("invoice_id", "position"),)
    id: Mapped[PK]
    invoice_id: Mapped[uuid.UUID] = mapped_column(_fk("invoices.id"))
    position: Mapped[int]
    description: Mapped[str | None]
    quantity: Mapped[Money]
    unit_price: Mapped[Money]
    amount: Mapped[Money]
    meta: Mapped[Json | None]


class ValidationIssue(Base):
    __tablename__ = "validation_issues"
    id: Mapped[PK]
    invoice_id: Mapped[uuid.UUID] = mapped_column(_fk("invoices.id"), index=True)
    code: Mapped[str]
    severity: Mapped[str]  # error | warning | info
    field: Mapped[str | None]
    message: Mapped[str]
    details: Mapped[Json | None]
    resolved_at: Mapped[datetime | None]
    created_at: Mapped[Created]


class Correction(Base):
    """Append-only: the app role has no UPDATE or DELETE here. Erasure deletes rows only through
    the SECURITY DEFINER function `erase_corrections(uuid[])` (ruling R36, migration 0001), and
    only for invoices already deleted."""

    __tablename__ = "corrections"
    id: Mapped[PK]
    invoice_id: Mapped[uuid.UUID] = mapped_column(index=True)  # no FK, see module docstring
    field_path: Mapped[str]
    old_value: Mapped[Json | None]
    new_value: Mapped[Json | None]
    user_id: Mapped[uuid.UUID | None]
    created_at: Mapped[Created]


class StageRun(Base):
    __tablename__ = "stage_runs"
    __table_args__ = (Index("ix_stage_runs_file_id_run_no", "file_id", "run_no"),)
    id: Mapped[PK]
    file_id: Mapped[uuid.UUID] = mapped_column(_fk("files.id"))
    # SET NULL: re-segmenting replaces documents but keeps the run history.
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        _fk("documents.id", "SET NULL"), index=True
    )
    run_no: Mapped[int]
    stage: Mapped[str]
    stage_version: Mapped[str | None]
    status: Mapped[str]  # running | succeeded | failed
    attempt: Mapped[int] = mapped_column(server_default="1")
    started_at: Mapped[Created]
    duration_ms: Mapped[int | None]
    error_code: Mapped[str | None]
    metrics: Mapped[Json | None]


class Reconciliation(Base):
    __tablename__ = "reconciliations"
    id: Mapped[PK]
    left_file_id: Mapped[uuid.UUID] = mapped_column(_fk("files.id"), index=True)
    right_file_id: Mapped[uuid.UUID] = mapped_column(_fk("files.id"), index=True)
    created_at: Mapped[Created]


class ReconciliationItem(Base):
    __tablename__ = "reconciliation_items"
    id: Mapped[PK]
    reconciliation_id: Mapped[uuid.UUID] = mapped_column(_fk("reconciliations.id"), index=True)
    left_invoice_id: Mapped[uuid.UUID | None] = mapped_column(_fk("invoices.id"), index=True)
    right_invoice_id: Mapped[uuid.UUID | None] = mapped_column(_fk("invoices.id"), index=True)
    outcome: Mapped[str]  # match | mismatch | missing_left | missing_right
    diffs: Mapped[Json | None]


class AuditLog(Base):
    """Append-only, IDs only: the app role has no UPDATE or DELETE here."""

    __tablename__ = "audit_log"
    id: Mapped[PK]
    user_id: Mapped[uuid.UUID | None]
    action: Mapped[str]
    object_type: Mapped[str | None]
    object_id: Mapped[uuid.UUID | None]
    ip: Mapped[str | None] = mapped_column(INET)
    at: Mapped[Created]


class SearchRequest(Base):
    """R42: smart-mode query parsing request; the API inserts it, the worker fills `result`."""

    __tablename__ = "search_requests"
    id: Mapped[PK]
    user_id: Mapped[uuid.UUID] = mapped_column(_fk("users.id"), index=True)
    query: Mapped[str]
    today: Mapped[date]
    status: Mapped[str] = mapped_column(server_default="pending")  # pending | done | failed
    result: Mapped[Json | None]
    created_at: Mapped[Created] = mapped_column(index=True)


class WorkerSettings(Base):
    """One row (id = 1): the settings the worker runs with, published at its startup (migration
    0002); GET /config reports them (contracts §5)."""

    __tablename__ = "worker_settings"
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default="1")
    settings: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[Created]


class RateCounter(Base):
    __tablename__ = "rate_counters"
    key: Mapped[str] = mapped_column(primary_key=True)
    window_start: Mapped[datetime] = mapped_column(primary_key=True)
    count: Mapped[int] = mapped_column(server_default="0")
