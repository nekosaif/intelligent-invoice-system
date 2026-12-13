"""B1/B2: the worker's process-wide gates (docintel.limits)."""

import asyncio

import pytest

from docintel import limits


def test_ocr_gate_admits_four_at_a_time() -> None:
    async def run() -> int:
        active = peak = 0

        async def read() -> None:
            nonlocal active, peak
            async with limits.admit("ocr"):
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1

        await asyncio.gather(*(read() for _ in range(12)))
        return peak

    assert asyncio.run(run()) == limits.OCR_IN_FLIGHT


def test_llm_gate_paces_starts_per_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    from docintel.config import get_settings

    monkeypatch.setattr(get_settings(), "LLM_RPM", 2)
    monkeypatch.setattr(get_settings(), "LLM_CONCURRENCY", 8)
    monkeypatch.setattr(limits, "WINDOW_S", 0.3)
    monkeypatch.setattr(limits, "_gates", {})

    async def run() -> list[float]:
        loop = asyncio.get_running_loop()
        starts: list[float] = []

        async def call() -> None:
            async with limits.admit("llm"):
                starts.append(loop.time())

        t0 = loop.time()
        await asyncio.gather(*(call() for _ in range(3)))
        return [t - t0 for t in starts]

    starts = asyncio.run(run())
    assert starts[1] < 0.1 and starts[2] >= 0.25  # the third waits for the window
