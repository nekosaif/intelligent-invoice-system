"""Local provider: Qwen3.5-9B behind vLLM's OpenAI-compatible server (compose `vllm-llm`).

Server side (compose.gpu.yaml): `--max-model-len 32768`, at most 4 images per prompt, and
xgrammar with `disable_any_whitespace` (vLLM 0.35 reads that flag only from the server's
--structured-outputs-config; a per-request field exists but the xgrammar backend ignores it).
"""

import base64
import json
import math
import time
from collections.abc import Sequence
from typing import Any

import httpx2
from pydantic import BaseModel, ValidationError

from docintel.ai.provider import (
    LLMContextOverflow,
    LLMInvalidOutput,
    LLMResult,
    Stage,
    inline_refs,
    media_type,
    stage_model,
)
from docintel.config import Settings
from docintel.errors import PermanentError, TransientError

MAX_MODEL_LEN = 32768  # == vllm-llm --max-model-len (a unit test checks compose)
MAX_IMAGES = 4  # == vllm-llm --limit-mm-per-prompt image cap (R19)
BASE_OUTPUT_TOKENS = 400
TOKENS_PER_ITEM = 60
# Measured with Qwen3.5's tokenizer on invoice layout lines: 1.9 chars/token (digits split one
# per token, amounts, IBANs, € signs). 1.5 leaves ~25 % margin; chars/3 under-counted by ~37 %.
CHARS_PER_TOKEN = 1.5
TEMPLATE_TOKENS = 32  # chat-template role markers and the empty think block
UNKNOWN_IMAGE_TOKENS = 3000  # non-PNG: assume no bigger than an A4 page at ~175 dpi
TIMEOUT = httpx2.Timeout(300.0, connect=5.0)  # a full extract call measured 15.9 s alone


def image_tokens(image: bytes) -> int:
    """Qwen3.5's processor: 16 px patches merged 2x2, so one token per 32x32 px (rounded up
    here; the server rounds to nearest), between 64 and 16384 tokens, plus start/end markers."""
    if image[:8] == b"\x89PNG\r\n\x1a\n" and image[12:16] == b"IHDR":
        w, h = int.from_bytes(image[16:20]), int.from_bytes(image[20:24])
        return min(max(math.ceil(w / 32) * math.ceil(h / 32), 64), 16384) + 2
    return UNKNOWN_IMAGE_TOKENS


def estimate_tokens(system: str, text: str, images: Sequence[bytes]) -> int:
    return (
        math.ceil((len(system) + len(text)) / CHARS_PER_TOKEN)
        + TEMPLATE_TOKENS
        + sum(image_tokens(i) for i in images)
    )


def response_format(schema: type[BaseModel]) -> dict[str, Any]:
    flat = inline_refs(schema.model_json_schema())
    return {
        "type": "json_schema",
        "json_schema": {"name": schema.__name__, "strict": True, "schema": flat},
    }


class LocalProvider:
    name = "local"

    def __init__(
        self, settings: Settings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        key_file = settings.LOCAL_LLM_API_KEY_FILE  # never logged: only the header carries it
        headers = {"Authorization": f"Bearer {key_file.read_text().strip()}"} if key_file else {}
        self.http = httpx2.AsyncClient(
            base_url=settings.LOCAL_LLM_BASE_URL,
            transport=transport,
            timeout=TIMEOUT,
            headers=headers,
        )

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
        kept = list(images[:MAX_IMAGES])  # page order kept; the rest reported, not sent
        estimate = estimate_tokens(system, text, kept)
        remaining = MAX_MODEL_LEN - estimate
        if remaining < BASE_OUTPUT_TOKENS:
            raise LLMContextOverflow(estimate=estimate, limit=MAX_MODEL_LEN)
        if expected_items is None:
            expected_items = sum(1 for line in text.splitlines() if line.strip())
        wanted = BASE_OUTPUT_TOKENS + TOKENS_PER_ITEM * expected_items
        max_tokens = min(remaining, wanted)
        body = {
            "model": stage_model(self.settings, stage),
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        *(
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{media_type(i)};base64,"
                                    + base64.b64encode(i).decode()
                                },
                            }
                            for i in kept
                        ),
                        {"type": "text", "text": text},
                    ],
                },
            ],
            "response_format": response_format(schema),
            "chat_template_kwargs": {"enable_thinking": False},
            "temperature": 0,  # deterministic (R19)
            "max_tokens": max_tokens,
        }
        started = time.monotonic()
        tokens_in = tokens_out = cached = 0
        for _ in range(2):  # invalid JSON gets one more try
            data = await self._post(body, estimate)
            usage = data.get("usage") or {}
            tokens_in += usage.get("prompt_tokens", 0)
            tokens_out += usage.get("completion_tokens", 0)
            cached += (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
            try:
                choice = data["choices"][0]
                finish, content = choice["finish_reason"], choice["message"]["content"]
            except (KeyError, IndexError, TypeError) as e:  # a 200 that isn't a completion
                raise TransientError("llm_unavailable") from e
            if finish == "length":  # temperature 0 would truncate again: no retry
                if max_tokens < wanted:  # the context cap cut the output budget
                    raise LLMContextOverflow(estimate=estimate, limit=MAX_MODEL_LEN)
                raise LLMInvalidOutput()
            try:
                parsed = schema.model_validate_json(content or "")
            except ValidationError:
                continue  # also catches what xgrammar may not enforce (date format, pattern)
            return LLMResult[T](
                parsed=parsed,
                model=data.get("model", body["model"]),
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cache_read_tokens=cached,
                latency_ms=int((time.monotonic() - started) * 1000),
                cost_usd=None,
                images_dropped=len(images) - len(kept),
            )
        raise LLMInvalidOutput()

    async def _post(self, body: dict[str, Any], estimate: int) -> dict[str, Any]:
        try:
            r = await self.http.post("/v1/chat/completions", json=body)
        except httpx2.ConnectTimeout as e:  # never reached the server: down, not slow
            raise TransientError("llm_unavailable") from e
        except httpx2.TimeoutException as e:  # read, write, pool: the call took too long
            raise TransientError("llm_timeout") from e
        except httpx2.TransportError as e:  # connect and other transport errors
            raise TransientError("llm_unavailable") from e
        # vLLM 0.35 (stack-verification §4): "Input length (N) exceeds model's maximum context
        # length (M)"
        if r.status_code == 400 and "maximum context length" in r.text:
            raise LLMContextOverflow(estimate=estimate, limit=MAX_MODEL_LEN)
        if r.status_code == 429 or r.status_code >= 500:
            raise TransientError("llm_unavailable")
        if r.status_code >= 400:
            raise PermanentError("llm_bad_request")
        try:
            data: dict[str, Any] = r.json()
        except json.JSONDecodeError as e:
            raise TransientError("llm_unavailable") from e
        return data
