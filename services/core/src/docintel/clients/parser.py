"""Client for the sandboxed parser (services/parser; contracts §3). Callers key on the HTTP
status: 422 -> PermanentError(reason) (the file is bad), 404 -> the blob left the cache: re-post
it once and retry, 503 busy|timeout and other 5xx or transport failures -> TransientError
(`parser_overloaded` / `parser_timeout`). Errors carry codes only, never file content."""

import base64
import binascii
import re
from collections.abc import AsyncIterable, Awaitable, Callable
from typing import Any, Literal

import httpx2
from pydantic import BaseModel, ValidationError

from docintel.config import get_settings
from docintel.errors import PermanentError, TransientError
from docintel.types import Span

# Tests swap in a MockTransport (tests/fakes.py); None means real HTTP.
TRANSPORT: httpx2.AsyncBaseTransport | None = None

# Deadlines exceed the parser's own (inspect 120 s, pages 60 s) so its 503 timeout arrives first.
_INSPECT_TIMEOUT = httpx2.Timeout(150.0, connect=5.0)
_PAGES_TIMEOUT = httpx2.Timeout(90.0, connect=5.0)
_REASON = re.compile(r"[a-z_]{1,40}")


class SheetMeta(BaseModel):
    index: int
    name: str
    n_rows: int
    n_cols: int


class InspectResult(BaseModel):
    sha256: str
    size: int
    kind: Literal["pdf", "image", "xlsx", "xls", "csv"]
    pages: int | None
    sheets_meta: list[SheetMeta] | None = None
    flags: list[str] = []


class RenderedPage(BaseModel):
    page_no: int
    width: int
    height: int
    spans: list[Span]
    needs_ocr: bool
    reason: str | None = None
    char_count: int = 0
    bad_char_ratio: float = 0.0
    hidden_text: bool = False
    image_coverage: float = 0.0
    truncated_spans: bool = False
    png_b64: str

    def png(self) -> bytes:
        try:
            return base64.b64decode(self.png_b64, validate=True)
        except binascii.Error:
            raise PermanentError("parser_bad_response") from None


def _reason(r: httpx2.Response, default: str) -> str:
    try:
        reason = r.json().get("reason")
    except (ValueError, AttributeError):
        return default
    return reason if isinstance(reason, str) and _REASON.fullmatch(reason) else default


def _check(r: httpx2.Response) -> None:
    if r.status_code == 422:
        raise PermanentError(_reason(r, "corrupt"))
    if r.status_code == 503 and _reason(r, "busy") == "timeout":
        raise TransientError("parser_timeout")
    if r.status_code >= 500 or r.status_code == 429:
        raise TransientError("parser_overloaded")
    if r.status_code >= 400:  # 404 handled by the caller; anything else is our bug
        raise PermanentError("parser_bad_request")


def _body(r: httpx2.Response) -> Any:
    try:
        return r.json()
    except ValueError:
        raise PermanentError("parser_bad_response") from None


def _parse[M: BaseModel](model: type[M], data: Any) -> M:
    try:
        return model.model_validate(data)
    except ValidationError:  # the message would quote the response: drop it
        raise PermanentError("parser_bad_response") from None


class ParserClient:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport or TRANSPORT

    def _http(self, timeout: httpx2.Timeout) -> httpx2.AsyncClient:
        # ponytail: one client per call, so nothing outlives an event loop
        return httpx2.AsyncClient(
            base_url=get_settings().PARSER_URL, timeout=timeout, transport=self._transport
        )

    async def _send(
        self, timeout: httpx2.Timeout, method: str, url: str, **kw: Any
    ) -> httpx2.Response:
        try:
            async with self._http(timeout) as http:
                return await http.request(method, url, **kw)
        except httpx2.TimeoutException:
            raise TransientError("parser_timeout") from None
        except httpx2.TransportError:
            raise TransientError("parser_overloaded") from None

    async def inspect(self, chunks: AsyncIterable[bytes], size: int, ext: str) -> InspectResult:
        """POST /blobs, streamed. Only the extension is sent as the declared name."""
        r = await self._send(
            _INSPECT_TIMEOUT,
            "POST",
            "/blobs",
            content=chunks,
            headers={"content-length": str(size), "x-declared-name": f"file.{ext}"},
        )
        if r.status_code == 404:
            raise TransientError("parser_overloaded")
        _check(r)
        return _parse(InspectResult, _body(r))

    async def pages(
        self,
        kind: Literal["pdf", "image"],
        sha256: str,
        start: int,
        end: int,
        repost: Callable[[], Awaitable[object]],
        dpi: int = 300,
    ) -> list[RenderedPage]:
        """Pages start..end (1-based inclusive, at most 8). On 404 `repost` puts the blob back
        once and the request is retried; a second 404 is transient (cache under pressure)."""
        params: dict[str, int] = {"start": start, "end": end}
        if kind == "pdf":
            params["dpi"] = dpi
        for first in (True, False):
            r = await self._send(_PAGES_TIMEOUT, "POST", f"/{kind}/{sha256}/pages", params=params)
            if r.status_code != 404:
                break
            if not first:
                raise TransientError("parser_overloaded")
            await repost()
        _check(r)
        body = _body(r)
        raw = body.get("pages") if isinstance(body, dict) else None
        pages = [_parse(RenderedPage, p) for p in raw or []]
        if [p.page_no for p in pages] != list(range(start, end + 1)):
            raise PermanentError("parser_bad_response")
        return pages
