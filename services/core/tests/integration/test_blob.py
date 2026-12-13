"""Needs `make up-test` (blob S3 on 127.0.0.1:$DOCINTEL_TEST_S3_PORT, default 58333) and the bucket
from `make bucket`."""

import asyncio
import functools
import hashlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing
from pathlib import Path

import pytest
from botocore.exceptions import ClientError  # type: ignore[import-untyped]

from docintel import blob
from docintel.blob import delete_prefix, get_bytes, iter_stream, new_dek, put_stream
from docintel.config import get_settings
from docintel.errors import PermanentError

pytestmark = pytest.mark.integration
REPO = Path(__file__).resolve().parents[4]
S3_PORT = os.environ.get("DOCINTEL_TEST_S3_PORT", "58333")  # as conftest.py / compose.test.yaml


def arun[**P](fn: Callable[P, Awaitable[None]]) -> Callable[P, None]:
    """No pytest-asyncio in the project: run each async test in its own event loop."""

    @functools.wraps(fn)
    def inner(*a: P.args, **k: P.kwargs) -> None:
        asyncio.run(fn(*a, **k))  # type: ignore[arg-type]

    return inner


@pytest.fixture(autouse=True)
def s3_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("S3_ENDPOINT", f"http://127.0.0.1:{S3_PORT}")
    monkeypatch.setenv("S3_ACCESS_KEY_FILE", str(REPO / "secrets" / "s3_access_key"))
    monkeypatch.setenv("S3_SECRET_KEY_FILE", str(REPO / "secrets" / "s3_secret_key"))
    monkeypatch.setenv("MASTER_KEY_FILE", str(REPO / "secrets" / "master_key"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def prefix() -> str:
    return f"test/{uuid.uuid4().hex}/"


async def agen(*parts: bytes) -> AsyncIterator[bytes]:
    for p in parts:
        yield p


@arun
async def test_roundtrip_and_hash(prefix: str) -> None:
    dek = new_dek()
    size, sha = await put_stream(prefix + "a", agen(b"ab", b"c"), dek, max_bytes=10)
    assert (size, sha) == (3, hashlib.sha256(b"abc").hexdigest())
    assert await get_bytes(prefix + "a", dek) == b"abc"
    assert await delete_prefix(prefix) == 1


@arun
async def test_multipart_roundtrip_streams(prefix: str) -> None:
    dek, mib = new_dek(), 1024 * 1024
    data = [bytes([i]) * 6 * mib for i in range(3)]  # 18 MiB: 2 full parts + a remainder
    size, sha = await put_stream(prefix + "big", agen(*data), dek, max_bytes=20 * mib)
    assert size == 18 * mib and sha == hashlib.sha256(b"".join(data)).hexdigest()
    assert b"".join([c async for c in iter_stream(prefix + "big", dek)]) == b"".join(data)
    await delete_prefix(prefix)


@arun
async def test_iter_stream_early_break(prefix: str) -> None:
    dek = new_dek()
    await put_stream(prefix + "z", agen(b"abc"), dek, 10)
    async with aclosing(iter_stream(prefix + "z", dek)) as it:
        async for _ in it:
            break
    await delete_prefix(prefix)


@arun
async def test_empty_object(prefix: str) -> None:
    dek = new_dek()
    assert (await put_stream(prefix + "e", agen(), dek, 10))[0] == 0
    assert await get_bytes(prefix + "e", dek) == b""
    await delete_prefix(prefix)


@arun
async def test_wrong_and_missing_key_cannot_read(prefix: str) -> None:
    dek = new_dek()
    await put_stream(prefix + "b", agen(b"x"), dek, max_bytes=10)
    with pytest.raises(ClientError):
        await get_bytes(prefix + "b", new_dek())
    await delete_prefix(prefix)


@arun
async def test_size_cap_removes_partial_object(prefix: str) -> None:
    mib = 1024 * 1024
    # small: over the cap before any part is sent
    with pytest.raises(PermanentError, match="too_large"):
        await put_stream(prefix + "c", agen(b"x" * 6, b"x" * 6), new_dek(), max_bytes=10)
    # large: a multipart upload is already open when the cap is hit
    with pytest.raises(PermanentError, match="too_large"):
        await put_stream(prefix + "d", agen(*[b"x" * 6 * mib] * 3), new_dek(), max_bytes=14 * mib)
    assert await delete_prefix(prefix) == 0
    async with blob._client() as s3:
        r = await s3.list_multipart_uploads(Bucket=get_settings().S3_BUCKET, Prefix=prefix)
        assert not r.get("Uploads")


@arun
async def test_delete_prefix_counts_and_is_idempotent(prefix: str) -> None:
    for n in "ab":
        await put_stream(prefix + n, agen(b"1"), new_dek(), 10)
    assert await delete_prefix(prefix) == 2
    assert await delete_prefix(prefix) == 0
