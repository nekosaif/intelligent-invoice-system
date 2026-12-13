"""The pipeline settings in effect (contracts §5), as GET /api/v1/config reports them.

Ablations restart the worker with other environment values, so /config must describe the
worker, not the api: the worker publishes its settings into the one-row `worker_settings` table
at startup (`publish_worker_settings`), and /config reads that row, falling back to the api's
own settings while no worker has started."""

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, get_args

import httpx2
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from docintel.ai.prompts import PROMPT_NAMES, load_prompt
from docintel.ai.provider import Stage, stage_model
from docintel.clients import ocr
from docintel.config import Settings, get_settings
from docintel.db.models import WorkerSettings
from docintel.db.session import session_scope
from docintel.pipeline.confidence import load_calibration


@lru_cache
def build_id() -> str:
    """A stable id of the running code: $BUILD_ID (set at image build), else a hash of every
    file in the installed docintel package (sources, prompts, calibration), computed once."""
    if env := os.environ.get("BUILD_ID"):
        return env
    root = Path(__file__).parent
    h = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:12]


async def ocr_engine(s: Settings) -> str:
    """The engine the OCR service actually runs (its /healthz), not this process's env."""
    try:
        async with httpx2.AsyncClient(
            base_url=s.OCR_URL, timeout=5.0, transport=ocr.TRANSPORT
        ) as http:
            engine = (await http.get("/healthz")).json().get("engine")
    except (httpx2.HTTPError, ValueError, AttributeError):
        return s.OCR_ENGINE
    return (
        engine
        if engine in get_args(Settings.model_fields["OCR_ENGINE"].annotation)
        else s.OCR_ENGINE
    )


def effective_settings(s: Settings) -> dict[str, Any]:
    """Exactly the contracts §5 keys (worker_settings_updated_at is added by GET /config)."""
    return {
        "provider": s.LLM_PROVIDER,
        "models": {st: stage_model(s, st) for st in get_args(Stage)},
        "prompt_versions": {n: load_prompt(n)[1] for n in PROMPT_NAMES},
        "extract_send_images": s.EXTRACT_SEND_IMAGES,
        "second_reader": s.SECOND_READER,
        "grounding_mode": s.GROUNDING_MODE,
        "ocr_engine": s.OCR_ENGINE,
        "review_threshold": s.REVIEW_THRESHOLD,
        "calibration_fitted": bool(load_calibration().get("fitted", False)),
        "llm_concurrency": s.LLM_CONCURRENCY,
        "private_mode": s.PRIVATE_MODE,
        "build_id": build_id(),
    }


async def publish_worker_settings() -> None:
    """Upsert this process's settings as the worker's (called once at worker startup)."""
    values = effective_settings(get_settings()) | {"ocr_engine": await ocr_engine(get_settings())}
    async with session_scope() as s:
        await s.execute(
            insert(WorkerSettings)
            .values(id=1, settings=values)
            .on_conflict_do_update(
                index_elements=["id"], set_={"settings": values, "updated_at": func.now()}
            )
        )


async def read_worker_settings() -> dict[str, Any] | None:
    """The worker's settings plus `worker_settings_updated_at` (ISO); None before a worker ran."""
    async with session_scope() as s:
        row = (await s.execute(select(WorkerSettings.settings, WorkerSettings.updated_at))).first()
    return None if row is None else row[0] | {"worker_settings_updated_at": row[1].isoformat()}
