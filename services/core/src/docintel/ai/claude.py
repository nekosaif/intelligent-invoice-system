"""Claude provider: structured outputs over the Messages API (official anthropic SDK)."""

import base64
import time
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import anthropic
from anthropic.types.beta import BetaUsage
from pydantic import BaseModel, ValidationError

from docintel.ai.provider import (
    LLMInvalidOutput,
    LLMRefused,
    LLMResult,
    Stage,
    media_type,
    stage_model,
)
from docintel.config import Settings
from docintel.errors import PermanentError, TransientError

MAX_TOKENS = 16000  # non-streaming default from the claude-api skill; stays under SDK timeouts
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# USD per million tokens: input, output, cache read. Cache writes (5-min TTL) bill 1.25x input.
# config.py has no price table, so it lives here. Source: claude-api skill model table and
# shared/prompt-caching.md § Economics (cache reads 0.1x input except where listed).
PRICES: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "claude-opus-5-5": (Decimal(4), Decimal(20), Decimal("0.20")),
    "claude-sonnet-5-5": (Decimal(2), Decimal(10), Decimal("0.10")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
    "claude-fable-5-2": (Decimal(8), Decimal(40), Decimal("0.20")),
    # Server-side fallback targets (fallbacks="default" can answer with these).
    "claude-opus-5": (Decimal(5), Decimal(25), Decimal("0.50")),
    "claude-opus-4-8": (Decimal(5), Decimal(25), Decimal("0.50")),
}


def _price(model: str, tokens_in: int, tokens_out: int, read: int, written: int) -> Decimal | None:
    if model not in PRICES:
        return None
    p_in, p_out, p_read = PRICES[model]
    total = tokens_in * p_in + tokens_out * p_out + read * p_read + written * p_in * Decimal("1.25")
    return total / 1_000_000


def cost_usd(requested: str, served: str, usage: BetaUsage) -> Decimal | None:
    """With a fallback, each sampling iteration at its own model's rates (the declined hop is
    billed too); else the whole usage at the serving model's. None if a model is unpriced."""
    hops = [h for h in usage.iterations or [] if h.type in ("message", "fallback_message")]
    if not hops:
        return _price(
            served,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_input_tokens or 0,
            usage.cache_creation_input_tokens or 0,
        )
    costs = [
        _price(
            getattr(h, "model", None) or requested,  # `message` entries may omit the model
            h.input_tokens,
            h.output_tokens,
            h.cache_read_input_tokens,
            h.cache_creation_input_tokens,
        )
        for h in hops
    ]
    if any(c is None for c in costs):
        return None
    return sum((c for c in costs if c is not None), Decimal(0))


class ClaudeProvider:
    name = "claude"

    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None) -> None:
        self.settings = settings
        self._client = client

    def get_client(self) -> anthropic.AsyncAnthropic:
        """Built on first use, so missing credentials fail the call (typed), not the import."""
        if self._client is None:
            key_file = self.settings.ANTHROPIC_API_KEY_FILE
            # No file, or the empty one `make secrets` writes for local mode: the SDK resolves
            # credentials itself (ANTHROPIC_API_KEY, `ant auth login`), else llm_no_credentials.
            key = (key_file.read_text().strip() if key_file.is_file() else "") or None
            try:
                self._client = anthropic.AsyncAnthropic(api_key=key)
            except anthropic.CredentialsError as e:  # a configured profile that can't be loaded
                raise PermanentError("llm_no_credentials") from e
        return self._client

    async def complete[T: BaseModel](
        self,
        *,
        stage: Stage,
        system: str,
        text: str,
        images: Sequence[bytes] = (),
        schema: type[T],
        expected_items: int | None = None,  # unused: Claude gets a fixed MAX_TOKENS
    ) -> LLMResult[T]:
        content: list[Any] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type(img),
                    "data": base64.standard_b64encode(img).decode(),
                },
            }
            for img in images
        ]
        content.append({"type": "text", "text": text})
        extra: dict[str, Any] = {}
        if self.settings.ANTHROPIC_INFERENCE_GEO:
            extra["inference_geo"] = self.settings.ANTHROPIC_INFERENCE_GEO
        model = stage_model(self.settings, stage)
        started = time.monotonic()
        try:
            # messages.create with a raw output_config.format, not messages.parse: parse
            # validates the text inside the call, so a mid-output refusal or a max_tokens cut
            # would surface as a ValidationError before stop_reason could be checked.
            response = await self.get_client().beta.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": self.settings.LLM_EFFORT,
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                },
                fallbacks="default",  # re-run a classifier decline on Anthropic's pick
                betas=[FALLBACK_BETA],
                **extra,
            )
        except anthropic.RateLimitError as e:
            raise TransientError("llm_rate_limited") from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:  # 401, 403
            raise PermanentError("llm_auth") from e  # a bad or unentitled key, not a long document
        except anthropic.APIStatusError as e:
            if e.status_code in (408, 409) or e.status_code >= 500:  # timeout, conflict, server
                raise TransientError("llm_unavailable") from e
            raise PermanentError("llm_bad_request") from e
        except anthropic.APITimeoutError as e:  # the SDK's own retries also timed out
            raise TransientError("llm_timeout") from e
        except anthropic.APIConnectionError as e:
            raise TransientError("llm_unavailable") from e
        except TypeError as e:
            # The SDK raises a bare TypeError when no key file, env key or profile exists.
            if "authentication method" in str(e):
                raise PermanentError("llm_no_credentials") from e
            raise
        latency_ms = int((time.monotonic() - started) * 1000)

        if response.stop_reason == "refusal":  # the whole fallback chain declined
            raise LLMRefused()
        if response.stop_reason != "end_turn":  # max_tokens: truncated JSON
            raise LLMInvalidOutput()
        # Text after the last `fallback` block is the answer of the model that finished.
        blocks = list(response.content)
        last_fallback = max((i for i, b in enumerate(blocks) if b.type == "fallback"), default=-1)
        answer = "".join(b.text for b in blocks[last_fallback + 1 :] if b.type == "text")
        try:
            parsed = schema.model_validate_json(answer)
        except ValidationError as e:
            raise LLMInvalidOutput() from e
        usage = response.usage
        return LLMResult[T](
            parsed=parsed,
            model=response.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            latency_ms=latency_ms,
            cost_usd=cost_usd(model, response.model, usage),
        )
