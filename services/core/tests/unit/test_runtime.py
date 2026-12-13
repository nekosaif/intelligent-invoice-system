"""runtime: the OCR engine the reader reports, and the build id."""

import asyncio
from collections.abc import Callable

import httpx2
import pytest

from docintel import runtime
from docintel.clients import ocr
from docintel.config import Settings


def _engine(handler: Callable[[httpx2.Request], httpx2.Response], env: str = "rapidocr") -> str:
    ocr.TRANSPORT = httpx2.MockTransport(handler)
    try:
        return asyncio.run(runtime.ocr_engine(Settings(OCR_ENGINE=env)))
    finally:
        ocr.TRANSPORT = None


def test_engine_comes_from_the_ocr_service() -> None:
    assert (
        _engine(lambda r: httpx2.Response(200, json={"engine": "paddleocr_vl"})) == "paddleocr_vl"
    )


@pytest.mark.parametrize(
    "resp",
    [
        httpx2.Response(500),
        httpx2.Response(200, json={}),
        httpx2.Response(200, json={"engine": "mystery"}),
        httpx2.Response(200, text="not json"),
    ],
)
def test_engine_falls_back_to_env(resp: httpx2.Response) -> None:
    assert _engine(lambda r: resp) == "rapidocr"


def test_engine_falls_back_when_unreachable() -> None:
    def boom(r: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    assert _engine(boom) == "rapidocr"


def test_build_id(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime.build_id.cache_clear()
    a = runtime.build_id()
    assert a == runtime.build_id() and len(a) == 12
    runtime.build_id.cache_clear()
    monkeypatch.setenv("BUILD_ID", "abc123")
    assert runtime.build_id() == "abc123"
    runtime.build_id.cache_clear()
