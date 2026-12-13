"""Response models for every LLM call (spec §7.1, §6, §10).

Rules from spec §7.1: every key required and nullable, no defaults, no minItems, key order
raw_text, evidence, value. No descriptions either: field definitions live in the prompts, and
the schema sent to small models stays short. `InvoiceExtraction.model_json_schema()` keeps its
$defs; Task 10's `inline_refs` inlines them for local models.

PairVerdict (Task 12), SheetMapping (Task 16) and ParsedQuery (Task 19) are defined here so the
prompts and their output models live together; those tasks import them, never redefine them.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema


def _real_date(v: str) -> str:
    date.fromisoformat(v)  # pattern alone lets 2026-13-45 through
    return v


IsoDate = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(_real_date)]
# Decimal's default schema is number-or-string; the model must emit a plain number.
Amount = Annotated[Decimal, WithJsonSchema({"type": "number"})]
# R39/R41: decoding cannot emit junk evidence or a digit-less amount ("," as raw_text). Schema
# only, never validation: Claude does not enforce patterns, and an off-pattern value must reach
# grounding (which nulls that one field), not fail the whole response.
LineId = Annotated[str, WithJsonSchema({"type": "string", "pattern": "^p[0-9]+l[0-9]+$"})]
AmountText = Annotated[str, WithJsonSchema({"type": "string", "pattern": ".*[0-9].*"})]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class StrField(_Strict):
    raw_text: str | None
    evidence: list[LineId]
    value: str | None


class NumField(_Strict):
    raw_text: AmountText | None
    evidence: list[LineId]
    value: float | None


class DateField(_Strict):
    raw_text: str | None
    evidence: list[LineId]
    value: IsoDate | None


class HeaderFields(_Strict):
    invoice_number: StrField
    invoice_date: DateField
    supplier_name: StrField
    customer_name: StrField
    subtotal: NumField
    tax: NumField
    total: NumField
    currency: StrField


class LineItem(_Strict):
    evidence: list[LineId]
    description: str | None
    quantity: Amount | None
    unit_price: Amount | None
    amount: Amount | None


class InvoiceExtraction(_Strict):
    document_type: Literal["invoice", "receipt", "credit_note", "other"]
    fields: HeaderFields
    line_items: list[LineItem]


class SecondRead(_Strict):
    """The second reader's answer (stage verify). document_type comes first, as in the
    extractor's schema: with the eight fields as the top-level object, the local model's first
    decoded choice (invoice_number.raw_text: null) made greedy decoding null every field on
    roughly half the documents (Task 18 fix round 1 addendum, R55)."""

    document_type: Literal["invoice", "receipt", "credit_note", "other"]
    fields: HeaderFields


class PairVerdict(_Strict):
    same_document: bool
    reason: str


class SheetColumns(_Strict):
    # 0-based column index per field. Explicit fields, not dict[str, int | None]: the Claude
    # SDK's strict transform turns a free-form dict into `properties: {}` (ruling R26).
    invoice_number: int | None
    invoice_date: int | None
    supplier_name: int | None
    customer_name: int | None
    subtotal: int | None
    tax: int | None
    total: int | None
    currency: int | None
    description: int | None
    quantity: int | None
    unit_price: int | None
    amount: int | None


class SheetMapping(_Strict):
    kind: Literal["register", "line_items", "single_invoice", "other"]
    header_row: int | None  # 0-based
    columns: SheetColumns


class ParsedQuery(_Strict):
    semantic_query: str | None
    supplier: str | None
    date_from: date | None
    date_to: date | None
    min_total: Amount | None
    max_total: Amount | None
    currency: str | None
