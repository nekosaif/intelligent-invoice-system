"""Client for the OCR service (services/ocr; contracts §3, rulings R14/R44). 422/413 ->
PermanentError(reason) (this image cannot be read); 503 busy, other 5xx and transport failures
-> TransientError("ocr_unavailable"); a timeout -> TransientError("ocr_timeout"). Errors carry
codes only, never page content."""

import base64
import binascii
import re
from typing import Any

import httpx2
from pydantic import BaseModel, ValidationError

from docintel.config import get_settings
from docintel.errors import PermanentError, TransientError
from docintel.types import Span

# Tests swap in a MockTransport (tests/fakes.py); None means real HTTP.
TRANSPORT: httpx2.AsyncBaseTransport | None = None

OCR_TIMEOUT_S = 180  # up to 4 full reads per request (rotation retry), contracts §3
_REASON = re.compile(r"[a-z_]{1,40}")


class OcrQuality(BaseModel):
    blur: float
    mean_conf: float


class OcrPage(BaseModel):
    engine: str
    width: int
    height: int
    spans: list[Span]
    rotation_applied: int
    png_b64: str | None = None  # R14: when set, this image replaces the page image
    quality: OcrQuality

    def png(self) -> bytes | None:
        if self.png_b64 is None:
            return None
        try:
            return base64.b64decode(self.png_b64, validate=True)
        except binascii.Error:
            raise PermanentError("ocr_bad_response") from None


def _reason(r: httpx2.Response) -> str:
    try:
        reason: Any = r.json().get("reason")
    except (ValueError, AttributeError):
        reason = None
    return reason if isinstance(reason, str) and _REASON.fullmatch(reason) else "ocr_rejected"


class OcrClient:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport or TRANSPORT

    async def read(self, png: bytes, rotation: bool = True) -> OcrPage:
        try:
            async with httpx2.AsyncClient(
                base_url=get_settings().OCR_URL,
                timeout=httpx2.Timeout(OCR_TIMEOUT_S, connect=5.0),
                transport=self._transport,
            ) as http:
                r = await http.post(
                    "/ocr",
                    content=png,
                    params={"rotation": "on" if rotation else "off"},
                    headers={"content-type": "image/png"},
                )
        except httpx2.TimeoutException:
            raise TransientError("ocr_timeout") from None
        except httpx2.TransportError:
            raise TransientError("ocr_unavailable") from None
        if r.status_code in (413, 422):
            raise PermanentError(_reason(r))
        if r.status_code >= 500 or r.status_code == 429:
            raise TransientError("ocr_unavailable")
        if r.status_code != 200:
            raise PermanentError("ocr_bad_request")
        try:
            return OcrPage.model_validate(r.json())
        except (ValueError, ValidationError):  # the message would quote the response: drop it
            raise PermanentError("ocr_bad_response") from None
