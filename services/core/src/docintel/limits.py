"""Process-wide admission for the model servers (Task 18 fix round 1, B1/B2).

Every workflow in a worker runs on DBOS's one background event loop, so a limiter per running
loop is a limiter per worker process:
- `llm`: at most LLM_CONCURRENCY calls in flight and LLM_RPM call starts per minute, shared by
  segmentation, extraction, the second reader, repair and column mapping (the `llm` queue only
  bounds workflows, and each workflow fans out on its own).
- `ocr`: at most OCR_IN_FLIGHT reads in flight, shared by page acquisition and the
  visible-text check (contracts §3: the core sends at most 4 OCR calls at once).
ponytail: per process; with several worker replicas the totals multiply. A shared limiter (a
Postgres or DBOS rate) is the upgrade when more than one worker runs.
"""

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from pydantic import BaseModel

from docintel.ai.provider import LLMProvider, LLMResult, Stage
from docintel.config import get_settings

OCR_IN_FLIGHT = 4
WINDOW_S = 60.0


class _Gate:
    def __init__(self, concurrency: int, per_minute: int | None) -> None:
        self.sem = asyncio.Semaphore(max(concurrency, 1))
        self.per_minute = per_minute
        self.starts: deque[float] = deque()
        self.lock = asyncio.Lock()

    async def _pace(self) -> None:
        if not self.per_minute:
            return
        async with self.lock:
            while True:
                now = time.monotonic()
                while self.starts and now - self.starts[0] >= WINDOW_S:
                    self.starts.popleft()
                if len(self.starts) < self.per_minute:
                    self.starts.append(now)
                    return
                await asyncio.sleep(WINDOW_S - (now - self.starts[0]))


_gates: dict[tuple[int, str], _Gate] = {}


def _gate(name: str) -> _Gate:
    key = (id(asyncio.get_running_loop()), name)
    gate = _gates.get(key)
    if gate is None:
        s = get_settings()
        gate = _Gate(s.LLM_CONCURRENCY, s.LLM_RPM) if name == "llm" else _Gate(OCR_IN_FLIGHT, None)
        _gates[key] = gate
    return gate


@asynccontextmanager
async def admit(name: str) -> AsyncIterator[None]:
    """`async with admit("llm"):` around one model call (or "ocr" around one OCR read)."""
    gate = _gate(name)
    async with gate.sem:
        await gate._pace()
        yield


class Admitted:
    """An LLMProvider behind the worker's one LLM gate (B1: LLM_CONCURRENCY calls in flight and
    LLM_RPM starts a minute across every workflow); keeps each answered call's result, so a
    stage can record usage even when it ends in an error (A5) or the caller drops it (B4)."""

    def __init__(self, inner: LLMProvider) -> None:
        self.inner = inner
        self.name = inner.name
        self.results: list[LLMResult[Any]] = []

    async def complete[T: BaseModel](
        self,
        *,
        stage: Stage,
        system: str,
        text: str,
        images: Sequence[bytes] = (),
        schema: type[T],
        expected_items: int | None = None,
    ) -> LLMResult[T]:
        async with admit("llm"):
            r = await self.inner.complete(
                stage=stage,
                system=system,
                text=text,
                images=images,
                schema=schema,
                expected_items=expected_items,
            )
        self.results.append(r)
        return r
