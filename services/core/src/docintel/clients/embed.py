"""Hugging Face TEI client (stack-verification §4): `POST /embed` returns L2-normalised
1024-dim vectors for Qwen3-Embedding-0.6B. Errors carry a code, never the input text."""

from collections.abc import Sequence

import httpx2

from docintel.config import get_settings
from docintel.errors import PermanentError, TransientError

MODEL = "Qwen/Qwen3-Embedding-0.6B"
DIMS = 1024
BATCH = 32  # TEI's default --max-client-batch-size
_TIMEOUT = httpx2.Timeout(60.0, connect=3.0)  # CPU TEI: a full 2000-char document takes ~1 s


def _client() -> httpx2.AsyncClient:
    # ponytail: one client per call (closed after), so nothing outlives an event loop; a
    # lifespan-owned client saves the connect when query volume makes it matter.
    return httpx2.AsyncClient(base_url=get_settings().EMBED_URL, timeout=_TIMEOUT)


async def post_embed(inputs: Sequence[str], timeout: float | None = None) -> list[list[float]]:
    """`timeout` (seconds) overrides the default per request."""
    async with _client() as http:
        return await _post(http, inputs, timeout)


async def _post(
    http: httpx2.AsyncClient, inputs: Sequence[str], timeout: float | None
) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(inputs), BATCH):
        batch = list(inputs[i : i + BATCH])
        try:
            r = await http.post(
                "/embed",
                json={"inputs": batch, "normalize": True, "truncate": True},
                timeout=_TIMEOUT if timeout is None else httpx2.Timeout(timeout, connect=3.0),
            )
        except httpx2.TransportError as e:
            raise TransientError("embed_unavailable") from e
        if r.status_code == 429 or r.status_code >= 500:
            raise TransientError("embed_unavailable")
        if r.status_code >= 400:
            raise PermanentError("embed_bad_request")
        try:
            vecs = r.json()
        except ValueError as e:
            raise PermanentError("embed_bad_response") from e
        if (
            not isinstance(vecs, list)
            or len(vecs) != len(batch)
            or any(not isinstance(v, list) or len(v) != DIMS for v in vecs)
        ):
            raise PermanentError("embed_bad_response")
        out += vecs
    return out
