"""GET /api/v1/config (admin, contracts §5): the non-secret pipeline settings in effect, with
exactly the contract's keys. eval/run.py records it and refuses runs that do not match.

They are the WORKER's settings (docintel.runtime: the worker publishes them at startup, and
ablations restart only the worker); the api's own settings stand in until a worker has run."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from docintel.auth.deps import Me, require_role
from docintel.runtime import effective_settings, read_worker_settings

router = APIRouter(tags=["config"])


@router.get("/config")
async def get_config(
    request: Request, _: Annotated[Me, Depends(require_role("admin"))]
) -> dict[str, Any]:
    return await read_worker_settings() or (
        effective_settings(request.app.state.settings) | {"worker_settings_updated_at": None}
    )
