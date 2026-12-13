"""One interface for every LLM call (spec §7): Claude in the cloud or Qwen on the local GPU.

Retries live in the `llm` queue (TransientError: 5 attempts); providers raise typed errors.
Rate limiting (LLM_RPM, LLM_CONCURRENCY) is the queue's job too, not the provider's.
"""

from collections.abc import Sequence
from decimal import Decimal
from functools import partial
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from docintel.config import Settings
from docintel.errors import PermanentError, TransientError

Stage = Literal["segment", "extract", "verify", "map", "query"]


class LLMResult[T: BaseModel](BaseModel):
    parsed: T
    model: str  # the model that answered (a Claude fallback can differ from the one asked)
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    latency_ms: int
    cost_usd: Decimal | None  # None for local
    images_dropped: int = 0  # local only: images past the per-call cap (R19)


class LLMProvider(Protocol):
    name: str

    async def complete[T: BaseModel](
        self,
        *,
        stage: Stage,
        system: str,
        text: str,
        images: Sequence[bytes] = (),
        schema: type[T],
        expected_items: int | None = None,  # output size hint; default: one per input line
    ) -> LLMResult[T]: ...


class LLMRefused(PermanentError):
    def __init__(self) -> None:
        super().__init__("llm_refused")

    def __reduce__(self) -> tuple[Any, ...]:  # pickle: __init__ takes no code (DBOS step errors)
        return (type(self), ())


class LLMInvalidOutput(TransientError):
    def __init__(self) -> None:
        super().__init__("llm_invalid_output")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), ())


class LLMContextOverflow(TransientError):
    """The request does not fit the model's context. Callers drop images, then shrink the chunk."""

    def __init__(self, *, estimate: int, limit: int) -> None:
        super().__init__("llm_context_overflow")
        self.estimate = estimate
        self.limit = limit

    def __reduce__(self) -> tuple[Any, ...]:
        return (partial(type(self), estimate=self.estimate, limit=self.limit), ())


def media_type(image: bytes) -> str:
    return "image/jpeg" if image[:2] == b"\xff\xd8" else "image/png"


def stage_model(settings: Settings, stage: Stage) -> str:
    model: str = getattr(settings, f"LLM_MODEL_{stage.upper()}")
    return model


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve every local `#/$defs/...` $ref in place and drop $defs (vLLM gets a flat schema)."""
    defs: dict[str, Any] = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                # ponytail: no cycle guard; our response models are not recursive.
                target = defs[node["$ref"].removeprefix("#/$defs/")]
                return walk({**target, **{k: v for k, v in node.items() if k != "$ref"}})
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    out: dict[str, Any] = walk(schema)
    return out


def get_provider(settings: Settings) -> LLMProvider:
    if settings.PRIVATE_MODE and settings.LLM_PROVIDER != "local":
        raise ValueError("PRIVATE_MODE forbids cloud LLM providers")  # Settings is mutable
    if settings.LLM_PROVIDER == "local":
        from docintel.ai.local import LocalProvider

        return LocalProvider(settings)
    from docintel.ai.claude import ClaudeProvider

    return ClaudeProvider(settings)
