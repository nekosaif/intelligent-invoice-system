"""Encrypted blob store (spec §14): every object has its own 256-bit key (SSE-C) on SeaweedFS's
S3 API; the key is stored wrapped (AES-256-GCM) under the master key from MASTER_KEY_FILE.
Nothing here logs or puts document bytes or keys into an exception message. Importing this
module pins the botocore/aiobotocore/boto3/aioboto3 loggers to WARNING, because at DEBUG they
print request parameters (the SSE-C key header)."""

import base64
import binascii
import hashlib
import logging
import os
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, suppress
from typing import Any

import aioboto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from docintel.config import get_settings
from docintel.errors import PermanentError

for _name in ("botocore", "aiobotocore", "boto3", "aioboto3"):
    logging.getLogger(_name).setLevel(logging.WARNING)

PART_SIZE = 8 * 1024 * 1024  # S3 minimum for non-final parts is 5 MiB
_WRAP_VERSION = b"\x01"
_NONCE_LEN = 12
_SSE = "AES256"


def new_dek() -> bytes:
    return os.urandom(32)


def _master_key() -> bytes:
    path = get_settings().MASTER_KEY_FILE
    try:
        key = base64.b64decode(path.read_bytes().strip(), validate=True)
    except OSError as exc:
        raise RuntimeError(f"master key file {path} is unreadable") from exc
    except binascii.Error as exc:
        raise RuntimeError(f"master key file {path} is not valid base64") from exc
    if len(key) != 32:
        raise RuntimeError(f"master key file {path} must hold 32 bytes, got {len(key)}")
    return key


def wrap(dek: bytes, aad: bytes) -> bytes:
    """version || nonce || ciphertext+tag. `aad` (the blob prefix) binds the key to its blob."""
    nonce = os.urandom(_NONCE_LEN)
    return _WRAP_VERSION + nonce + AESGCM(_master_key()).encrypt(nonce, dek, aad)


def unwrap(wrapped: bytes, aad: bytes) -> bytes:
    failed = ValueError("wrapped key failed authentication")
    if wrapped[:1] != _WRAP_VERSION or len(wrapped) < 1 + _NONCE_LEN + 16:
        raise failed
    nonce, body = wrapped[1 : 1 + _NONCE_LEN], wrapped[1 + _NONCE_LEN :]
    try:
        return AESGCM(_master_key()).decrypt(nonce, body, aad)
    except InvalidTag:
        raise failed from None


def _client() -> Any:
    s = get_settings()
    return aioboto3.Session().client(
        "s3",
        endpoint_url=s.S3_ENDPOINT,
        aws_access_key_id=s.S3_ACCESS_KEY_FILE.read_text().strip(),
        aws_secret_access_key=s.S3_SECRET_KEY_FILE.read_text().strip(),
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


async def put_stream(
    key: str, chunks: AsyncIterator[bytes], dek: bytes, max_bytes: int
) -> tuple[int, str]:
    """Stream `chunks` into S3 under SSE-C; returns (size, sha256 hex). Past `max_bytes` the
    upload is aborted, nothing is left behind and PermanentError("too_large") is raised."""
    bucket = get_settings().S3_BUCKET
    sse = {"SSECustomerAlgorithm": _SSE, "SSECustomerKey": dek}
    sha, size, buf = hashlib.sha256(), 0, bytearray()
    parts: list[dict[str, Any]] = []
    upload_id: str | None = None
    async with _client() as s3:

        async def send(data: bytes) -> None:
            nonlocal upload_id
            if upload_id is None:
                upload_id = (await s3.create_multipart_upload(Bucket=bucket, Key=key, **sse))[
                    "UploadId"
                ]
            n = len(parts) + 1
            r = await s3.upload_part(
                Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=n, Body=data, **sse
            )
            parts.append({"ETag": r["ETag"], "PartNumber": n})

        try:
            async for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    raise PermanentError("too_large")
                sha.update(chunk)
                buf += chunk
                while len(buf) >= PART_SIZE:
                    await send(bytes(buf[:PART_SIZE]))
                    del buf[:PART_SIZE]
            if upload_id is None:  # fits in one part: no multipart needed
                await s3.put_object(Bucket=bucket, Key=key, Body=bytes(buf), **sse)
            else:
                if buf:
                    await send(bytes(buf))
                await s3.complete_multipart_upload(
                    Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
                )
        except BaseException:
            if upload_id is not None:
                with suppress(Exception):  # the original error matters more
                    await s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
            raise
    return size, sha.hexdigest()


async def get_bytes(key: str, dek: bytes) -> bytes:
    async with aclosing(iter_stream(key, dek)) as it:
        return b"".join([c async for c in it])


async def iter_stream(key: str, dek: bytes) -> AsyncGenerator[bytes]:
    async with _client() as s3:
        r = await s3.get_object(
            Bucket=get_settings().S3_BUCKET,
            Key=key,
            SSECustomerAlgorithm=_SSE,
            SSECustomerKey=dek,
        )
        async for chunk in r["Body"].iter_chunks(1024 * 1024):
            yield chunk


async def delete_prefix(prefix: str) -> int:
    """Delete every object whose key starts with `prefix` (end it with "/" to mean a folder).
    Returns how many were deleted; a second call returns 0."""
    bucket, count = get_settings().S3_BUCKET, 0
    async with _client() as s3:
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
        async for page in pages:
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                r = await s3.delete_objects(Bucket=bucket, Delete={"Objects": objs, "Quiet": True})
                errors = r.get("Errors") or []
                if errors:  # counts and codes only, never keys
                    codes = sorted({str(e.get("Code")) for e in errors})
                    raise RuntimeError(f"{len(errors)} objects failed to delete: {codes}")
                count += len(objs)
    return count
