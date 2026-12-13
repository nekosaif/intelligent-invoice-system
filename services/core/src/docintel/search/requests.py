"""Smart-mode query parsing in the worker (ruling R42): the api never calls the LLM.

The api inserts a `search_requests` row (query text, today), enqueues `parse_search_request`
with the row id only, polls the row and deletes it (api/search.py). Here the worker reads the
row, runs search.smart.parse_query with the configured provider and writes the ParsedQuery (or
status `failed`) back. DBOS records workflow arguments, step results and step errors in its
system tables, so the step takes an id, returns None and never raises: the query text stays in
the row, which the api deletes and `docintel.cli retention` purges after an hour.

The worker registers the queue with `register()` (from workflows.register_queues) and must
import this module before DBOS.launch() so the workflow is known for recovery.
"""

import logging
from functools import lru_cache
from typing import Any
from uuid import UUID

from dbos import DBOS
from sqlalchemy import select, update

from docintel.ai.prompts import load_prompt
from docintel.ai.provider import LLMProvider, get_provider
from docintel.config import get_settings
from docintel.db.models import SearchRequest
from docintel.db.session import session_scope
from docintel.limits import Admitted
from docintel.pipeline import persist
from docintel.search.smart import parse_query

log = logging.getLogger(__name__)

QUEUE = "query"
WORKFLOW = "parse_search_request"
# ponytail: a fixed global cap on parse calls; per user it is api/search.SMART_LIMIT. Make it a
# setting if cloud cost or GPU load needs tuning.
QUERY_RPM = 30


@lru_cache
def llm() -> LLMProvider:
    return get_provider(get_settings())


@DBOS.step(name="parse_query")
async def _parse(request_id: UUID) -> None:
    try:
        async with session_scope() as s:
            row = (
                await s.execute(
                    select(SearchRequest.query, SearchRequest.today).where(
                        SearchRequest.id == request_id, SearchRequest.status == "pending"
                    )
                )
            ).one_or_none()
        if row is None:  # the api gave up and deleted it (or it was purged)
            return
        try:
            # The worker's one LLM gate (limits.py) covers smart-search parsing too (B1).
            provider = Admitted(llm())
            try:
                parsed = await parse_query(row.query, provider, row.today)
            finally:
                await _record_usage(provider)
            values: dict[str, Any] = {"status": "done", "result": parsed.model_dump(mode="json")}
        except Exception as e:
            log.warning(
                "smart query parse failed",
                extra={"request_id": str(request_id), "error": type(e).__name__},
            )
            values = {"status": "failed", "result": None}
        async with session_scope() as s:
            await s.execute(
                update(SearchRequest)
                .where(SearchRequest.id == request_id, SearchRequest.status == "pending")
                .values(**values)
            )
    except Exception as e:  # e.g. the database: its messages can carry the bound query text
        log.warning(
            "smart query request failed",
            extra={"request_id": str(request_id), "error": type(e).__name__},
        )


async def _record_usage(provider: Admitted) -> None:
    """I10: the parse call's usage as an extraction_runs row of no document (migration 0003).
    Never the query text: raw_output carries the stage only."""
    if provider.results:
        run = persist.Run(
            provider.name, "query", load_prompt("query")[1], provider.results, {"stage": "query"}
        )
        async with session_scope() as s:
            await persist.record_run(s, None, run)


@DBOS.workflow(name=WORKFLOW)
async def parse_search_request(request_id: UUID) -> None:
    await _parse(request_id)


def register() -> None:
    """The `query` queue: one parse at a time across workers, at most QUERY_RPM a minute, polled
    often because a person is waiting. Safe to call again."""
    DBOS.register_queue(
        QUEUE,
        global_concurrency=1,
        limiter={"limit": QUERY_RPM, "period": 60.0},
        polling_interval_sec=0.2,
    )
