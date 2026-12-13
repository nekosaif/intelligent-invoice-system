import asyncio
import base64
import logging
from collections.abc import Iterator
from contextlib import aclosing
from pathlib import Path
from typing import Any

import pytest

from docintel import blob
from docintel.config import get_settings


@pytest.fixture(autouse=True)
def master(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    f = tmp_path / "master_key"
    f.write_text(base64.b64encode(bytes(range(32))).decode())
    monkeypatch.setenv("MASTER_KEY_FILE", str(f))
    get_settings.cache_clear()
    yield f
    get_settings.cache_clear()


def test_wrap_roundtrip_layout_and_fresh_nonce() -> None:
    dek = blob.new_dek()
    w = blob.wrap(dek, b"d/1/")
    assert blob.unwrap(w, b"d/1/") == dek
    assert w[0] == 1 and len(w) == 1 + 12 + 32 + 16
    assert blob.wrap(dek, b"d/1/") != w


def test_tamper_fails() -> None:
    w = blob.wrap(blob.new_dek(), b"p")
    for bad in (w[:-1] + bytes([w[-1] ^ 1]), w[:5] + bytes([w[5] ^ 1]) + w[6:]):
        with pytest.raises(ValueError, match="failed authentication"):
            blob.unwrap(bad, b"p")
    with pytest.raises(ValueError, match="failed authentication"):
        blob.unwrap(b"\x02" + w[1:], b"p")


def test_wrong_aad_fails() -> None:
    w = blob.wrap(blob.new_dek(), b"d/1/")
    with pytest.raises(ValueError, match="failed authentication"):
        blob.unwrap(w, b"d/2/")


def test_master_key_missing_or_wrong_length(master: Path) -> None:
    master.write_text(base64.b64encode(b"short").decode())
    with pytest.raises(RuntimeError, match="32 bytes"):
        blob.wrap(b"x" * 32, b"p")
    master.unlink()
    with pytest.raises(RuntimeError, match="unreadable"):
        blob.wrap(b"x" * 32, b"p")


def test_short_wrapped_value_fails() -> None:
    with pytest.raises(ValueError, match="failed authentication"):
        blob.unwrap(b"\x01abc", b"p")


def test_aws_loggers_pinned_to_warning() -> None:
    for n in ("botocore", "aiobotocore", "boto3", "aioboto3"):
        assert logging.getLogger(n).getEffectiveLevel() >= logging.WARNING


class _FakeS3:
    closed = False

    async def __aenter__(self) -> "_FakeS3":
        return self

    async def __aexit__(self, *a: object) -> None:
        self.closed = True

    def get_paginator(self, _: str) -> "_FakeS3":
        return self

    async def paginate(self, **_: Any) -> Any:
        yield {"Contents": [{"Key": "p/1"}, {"Key": "p/2"}]}

    async def delete_objects(self, **_: Any) -> dict[str, Any]:
        return {"Errors": [{"Key": "p/1", "Code": "AccessDenied", "Message": "m"}]}

    async def get_object(self, **_: Any) -> dict[str, Any]:
        class Body:
            async def iter_chunks(self, _: int) -> Any:
                for _i in range(10):
                    yield b"x"

        return {"Body": Body()}


def test_delete_prefix_raises_on_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blob, "_client", lambda: _FakeS3())
    with pytest.raises(RuntimeError, match="1 objects failed to delete") as e:
        asyncio.run(blob.delete_prefix("p/"))
    assert "p/1" not in str(e.value)


def test_iter_stream_early_break_closes_client(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeS3()
    monkeypatch.setattr(blob, "_client", lambda: fake)

    async def go() -> None:
        async with aclosing(blob.iter_stream("k", b"x" * 32)) as it:
            async for _ in it:
                break

    asyncio.run(go())
    assert fake.closed
