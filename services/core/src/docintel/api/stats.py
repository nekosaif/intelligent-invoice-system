"""GET /api/v1/stats (spec §12, contracts §8), every number computed in SQL.

- straight_through_rate: share of invoices on completed documents with review_status
  auto_approved; review_rate: the share that went to a person (any other status). 0.0 when
  there are none.
- corrections_by_field: corrections per field path with line indexes dropped
  (`line_items[2].amount` -> `line_items.amount`).
- stage_latency_ms: p50/p95 (percentile_cont) of succeeded stage_runs.duration_ms per stage.
- cost_usd_per_document: Σ extraction_runs.usage.cost_usd of document runs / documents with at
  least one costed run (local runs record no cost and do not dilute it); null when no run
  recorded a cost. Runs of no document (smart-search parses) count in cost_usd_total only.
- documents_by_status: documents per status.
- invoices_total; review_backlog: invoices awaiting a decision (review_status needs_review) and
  the oldest one's created_at; failures_by_code: failed documents plus failed, rejected and
  partly failed live files, by error code; cost_usd_total: Σ cost_usd (contracts §9).
Corrections exclude confirmations (old == new) and decision reasons. Costs are to_wire strings
of the value rounded to 6 decimals.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.auth.deps import Me, require_role
from docintel.db.session import session_scope
from docintel.money import to_wire

router = APIRouter(tags=["stats"])

RATES = text(
    "SELECT coalesce(count(*) FILTER (WHERE i.review_status = 'auto_approved')::float8 "
    "  / NULLIF(count(*), 0), 0) AS straight_through_rate, "
    "coalesce(count(*) FILTER (WHERE i.review_status <> 'auto_approved')::float8 "
    "  / NULLIF(count(*), 0), 0) AS review_rate "
    "FROM invoices i JOIN documents d ON d.id = i.document_id WHERE d.status = 'completed'"
)
# Confirmations (old == new) and decision reasons are not corrections.
CORRECTIONS = text(
    r"SELECT regexp_replace(field_path, '\[\d+\]', '', 'g') AS field, count(*) "
    "FROM corrections WHERE old_value IS DISTINCT FROM new_value "
    "AND field_path <> 'review_reason' GROUP BY 1"
)
LATENCY = text(
    "SELECT stage, percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50, "
    "percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95 "
    "FROM stage_runs WHERE status = 'succeeded' AND duration_ms IS NOT NULL GROUP BY stage"
)
# CASE guards the cast: a cost that is not a plain number is ignored, never a 500.
COST = text(
    "WITH r AS (SELECT document_id, CASE WHEN usage->>'cost_usd' ~ "
    "'^-?[0-9]+(\\.[0-9]+)?([eE][-+]?[0-9]+)?$' THEN (usage->>'cost_usd')::numeric END AS c "
    "FROM extraction_runs) "
    "SELECT sum(c) AS total, "
    "sum(c) FILTER (WHERE document_id IS NOT NULL) "
    "/ NULLIF(count(DISTINCT document_id) FILTER (WHERE c IS NOT NULL), 0) AS per_doc "
    "FROM r"
)
DOCUMENTS = text("SELECT status, count(*) FROM documents GROUP BY status")
INVOICES = text(
    "SELECT count(*) AS total, count(*) FILTER (WHERE review_status = 'needs_review') AS backlog, "
    "min(created_at) FILTER (WHERE review_status = 'needs_review') AS oldest FROM invoices"
)
# Failed documents and failed, rejected or partly failed live files, by error code.
FAILURES = text(
    "SELECT code, count(*) FROM ("
    "  SELECT error_code AS code FROM documents WHERE status = 'failed' "
    "  UNION ALL SELECT error_code FROM files WHERE deleted_at IS NULL "
    "  AND status IN ('failed', 'rejected', 'completed_with_errors')"
    ") f WHERE code IS NOT NULL GROUP BY code"
)
_COST_PLACES = Decimal("0.000001")


class Percentiles(BaseModel):
    p50: float
    p95: float


class Backlog(BaseModel):
    count: int
    oldest_created_at: datetime | None


class Stats(BaseModel):
    straight_through_rate: float
    review_rate: float
    corrections_by_field: dict[str, int]
    stage_latency_ms: dict[str, Percentiles]
    cost_usd_per_document: str | None
    documents_by_status: dict[str, int]
    invoices_total: int
    review_backlog: Backlog
    failures_by_code: dict[str, int]
    cost_usd_total: str | None


def _cost(d: Decimal | None) -> str | None:
    return None if d is None else to_wire(d.quantize(_COST_PLACES))


async def compute_stats(s: AsyncSession) -> dict[str, Any]:
    rates = (await s.execute(RATES)).one()
    cost = (await s.execute(COST)).one()
    inv = (await s.execute(INVOICES)).one()
    return {
        "straight_through_rate": rates.straight_through_rate,
        "review_rate": rates.review_rate,
        "corrections_by_field": {r[0]: r[1] for r in await s.execute(CORRECTIONS)},
        "stage_latency_ms": {
            r.stage: {"p50": r.p50, "p95": r.p95} for r in await s.execute(LATENCY)
        },
        "cost_usd_per_document": _cost(cost.per_doc),
        "documents_by_status": {r[0]: r[1] for r in await s.execute(DOCUMENTS)},
        "invoices_total": inv.total,
        "review_backlog": {"count": inv.backlog, "oldest_created_at": inv.oldest},
        "failures_by_code": {r[0]: r[1] for r in await s.execute(FAILURES)},
        "cost_usd_total": _cost(cost.total),
    }


@router.get("/stats")
async def stats(_: Annotated[Me, Depends(require_role("viewer"))]) -> Stats:
    async with session_scope() as s:
        return Stats(**await compute_stats(s))
