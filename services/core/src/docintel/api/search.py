"""GET /api/v1/search (spec §10, §12): keyword, semantic, hybrid, smart. Minimum role viewer.

Wire with `router.include_router(search.router)` under the /api/v1 router in api/app.py.
Ruling R42: the api never calls the LLM. Smart mode's parse is a round trip through the worker
(search/requests.py): insert a search_requests row, enqueue the workflow with the row id only,
poll the row for up to POLL_TIMEOUT_S, read and delete it. Over the per-user limit, on timeout or
on a failed parse, smart runs as plain hybrid and the response says `smart_limited: true`.
"""

import asyncio
import time
from datetime import date
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, insert

from docintel.ai.schema import ParsedQuery
from docintel.auth import ratelimit
from docintel.auth.deps import Me, require_role
from docintel.db.models import SearchRequest
from docintel.db.session import session_scope
from docintel.errors import PermanentError, TransientError
from docintel.pipeline.workflows import dbos_client
from docintel.search.query import QueryParser, SearchParams, search
from docintel.search.requests import QUEUE, WORKFLOW

router = APIRouter(tags=["search"])
viewer = require_role("viewer")
SMART_LIMIT, SMART_WINDOW_S = 10, 60  # parses per user per window; past it, plain hybrid


POLL_TIMEOUT_S, POLL_EVERY_S = 10.0, 0.1


class WorkerParser:
    """QueryParser for one request. `fell_back`: it was asked and the worker gave no parse."""

    def __init__(self, user_id: UUID) -> None:
        self.user_id = user_id
        self.fell_back = False

    async def __call__(self, q: str, today: date) -> ParsedQuery | None:
        self.fell_back = True
        async with session_scope() as s:
            rid = (
                await s.execute(
                    insert(SearchRequest)
                    .values(user_id=self.user_id, query=q, today=today)
                    .returning(SearchRequest.id)
                )
            ).scalar_one()
        try:
            await dbos_client().enqueue_async(
                {"queue_name": QUEUE, "workflow_name": WORKFLOW, "workflow_id": f"search:{rid}"},
                rid,
            )
            end = time.monotonic() + POLL_TIMEOUT_S
            while time.monotonic() < end:
                await asyncio.sleep(POLL_EVERY_S)
                async with session_scope() as s:
                    row = (
                        await s.execute(
                            delete(SearchRequest)
                            .where(SearchRequest.id == rid, SearchRequest.status != "pending")
                            .returning(SearchRequest.status, SearchRequest.result)
                        )
                    ).one_or_none()
                if row is not None:
                    if row.status != "done":
                        return None
                    self.fell_back = False
                    return ParsedQuery.model_validate(row.result)
            return None
        finally:  # timeout, failure or cancellation: the query text does not stay behind
            async with session_scope() as s:
                await s.execute(delete(SearchRequest).where(SearchRequest.id == rid))


def get_query_parser(me: Annotated[Me, Depends(viewer)]) -> QueryParser:
    return WorkerParser(me.id)


@router.get(
    "/search",
    description=(
        'Returns {"items", "total", "parsed"} plus "smart_limited": true when smart mode ran '
        'as plain hybrid (per-user limit, parse timeout or failure). "total" is the number '
        "of ranked candidates, not a match count."
    ),
)
async def search_route(
    p: Annotated[SearchParams, Query()],
    me: Annotated[Me, Depends(viewer)],
    parse: Annotated[QueryParser, Depends(get_query_parser)],
) -> dict[str, Any]:
    limited = p.mode == "smart" and not await ratelimit.hit(
        f"smart:{me.id}", SMART_LIMIT, SMART_WINDOW_S
    )
    try:
        async with session_scope() as s:
            out = await search(s, p, parse=None if limited else parse)
    except (TransientError, PermanentError) as e:  # semantic mode without the embed service
        raise HTTPException(503, e.code) from e
    if limited or (p.mode == "smart" and getattr(parse, "fell_back", False)):
        out["smart_limited"] = True
    return out
