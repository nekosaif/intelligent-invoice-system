"""GET /metrics: Prometheus text for the spec §15 series, read from the database at scrape time.

Served at the root path, never under /api/v1 (ruling R4). Caddy only forwards `/api/*` to the
api, so /metrics is reachable on the internal network alone; AuthGate still requires a caller,
and this route requires an admin, so Prometheus scrapes with an admin API key
(`authorization: {type: Bearer, credentials_file: ...}`). The api and the worker are separate
processes, so the numbers come from the database (the shared truth), not in-process counters.
Values are gauges of what the database holds now (erasure lowers them).

Not exported: DBOS queue depth (lives in the DBOS system database); `docintel_files{status=
"uploaded"|"processing"}` is the stand-in.
"""

from collections.abc import Iterable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from prometheus_client.core import GaugeMetricFamily, HistogramMetricFamily, Metric
from prometheus_client.registry import Collector
from prometheus_client.utils import floatToGoString
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from docintel.auth.deps import Me, require_role
from docintel.db.session import session_scope

router = APIRouter(tags=["operations"])

BUCKETS_S = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0)

_GAUGES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    (
        "docintel_files",
        "Live files by status.",
        ("status",),
        "SELECT status, count(*) FROM files WHERE deleted_at IS NULL GROUP BY 1",
    ),
    (
        "docintel_documents",
        "Documents by status.",
        ("status",),
        "SELECT status, count(*) FROM documents GROUP BY 1",
    ),
    (
        "docintel_invoices",
        "Invoices by review status.",
        ("review_status",),
        "SELECT review_status, count(*) FROM invoices GROUP BY 1",
    ),
    (
        "docintel_pages",
        "Stored pages by reader source and engine.",
        ("source", "engine"),
        "SELECT source, coalesce(engine, ''), count(*) FROM pages GROUP BY 1, 2",
    ),
    (
        "docintel_validation_issues",
        "Open validation issues by code and severity.",
        ("code", "severity"),
        "SELECT code, severity, count(*) FROM validation_issues WHERE resolved_at IS NULL "
        "GROUP BY 1, 2",
    ),
    (
        "docintel_corrections",
        "Human corrections by field (line indexes dropped).",
        ("field",),
        r"SELECT regexp_replace(field_path, '\[\d+\]', '', 'g'), count(*) FROM corrections "
        "WHERE old_value IS DISTINCT FROM new_value AND field_path <> 'review_reason' "
        "GROUP BY 1",
    ),
    (
        "docintel_llm_tokens",
        "LLM tokens recorded in extraction runs.",
        ("provider", "model", "direction"),
        "SELECT provider, model, d.dir, sum((usage->>(d.dir || '_tokens'))::numeric) "
        "FROM extraction_runs CROSS JOIN (VALUES ('input'), ('output')) AS d(dir) "
        "WHERE jsonb_typeof(usage->(d.dir || '_tokens')) = 'number' GROUP BY 1, 2, 3",
    ),
    (
        "docintel_llm_cost_usd",
        "LLM cost in USD recorded in extraction runs (cloud provider only).",
        ("provider", "model"),
        "SELECT provider, model, sum(CASE WHEN usage->>'cost_usd' ~ "
        "'^-?[0-9]+(\\.[0-9]+)?([eE][-+]?[0-9]+)?$' THEN (usage->>'cost_usd')::numeric END) "
        "FROM extraction_runs GROUP BY 1, 2 HAVING count(usage->>'cost_usd') > 0",
    ),
)

_HIST_BUCKETS = text(
    "SELECT r.stage, b.le, count(*) FILTER (WHERE r.duration_ms <= b.le * 1000) "
    "FROM stage_runs r CROSS JOIN unnest(CAST(:les AS float8[])) AS b(le) "
    "WHERE r.status = 'succeeded' AND r.duration_ms IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2"
)
_HIST_TOTALS = text(
    "SELECT stage, count(*), sum(duration_ms) / 1000.0 FROM stage_runs "
    "WHERE status = 'succeeded' AND duration_ms IS NOT NULL GROUP BY 1"
)


class _Snapshot(Collector):
    def __init__(self, families: list[Metric]) -> None:
        self.families = families

    def collect(self) -> Iterable[Metric]:
        return self.families


async def collect(s: AsyncSession) -> list[Metric]:
    out: list[Metric] = []
    for name, doc, labels, sql in _GAUGES:
        g = GaugeMetricFamily(name, doc, labels=list(labels))
        for *values, n in await s.execute(text(sql)):
            g.add_metric([str(v) for v in values], float(n))
        out.append(g)

    buckets: dict[str, list[tuple[str, float]]] = {}
    for stage, le, n in await s.execute(_HIST_BUCKETS, {"les": list(BUCKETS_S)}):
        buckets.setdefault(stage, []).append((floatToGoString(le), float(n)))  # type: ignore[no-untyped-call]
    h = HistogramMetricFamily(
        "docintel_stage_duration_seconds", "Succeeded stage attempt durations.", labels=["stage"]
    )
    for stage, n, total in await s.execute(_HIST_TOTALS):
        h.add_metric([stage], [*buckets.get(stage, []), ("+Inf", float(n))], sum_value=float(total))
    out.append(h)
    return out


@router.get("/metrics", include_in_schema=False)
async def metrics(_: Annotated[Me, Depends(require_role("admin"))]) -> Response:
    async with session_scope() as s:
        families = await collect(s)
    body: Any = generate_latest(_Snapshot(families))
    return Response(body, media_type=CONTENT_TYPE_LATEST)
