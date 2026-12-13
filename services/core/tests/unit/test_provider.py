"""LLM provider layer (Task 10): request shapes, failure mapping, cost, local budgets.

No network, no GPU, no key: Claude runs through a real AsyncAnthropic on an httpx2
MockTransport, the local provider through a MockTransport standing in for vLLM.
"""

import asyncio
import base64
import json
import os
import re
import struct
from collections.abc import Coroutine
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel, ConfigDict

from docintel.ai import schema as ai_schema
from docintel.ai.claude import ClaudeProvider
from docintel.ai.local import (
    CHARS_PER_TOKEN,
    MAX_IMAGES,
    MAX_MODEL_LEN,
    LocalProvider,
    image_tokens,
    response_format,
)
from docintel.ai.provider import (
    LLMContextOverflow,
    LLMInvalidOutput,
    LLMRefused,
    get_provider,
    inline_refs,
)
from docintel.ai.schema import DateField, InvoiceExtraction
from docintel.config import Settings
from docintel.errors import PermanentError, TransientError
from tests.fakes import FakeLLM

REPO = Path(__file__).resolve().parents[4]
ALL_MODELS = [
    m
    for m in vars(ai_schema).values()
    if isinstance(m, type)
    and issubclass(m, BaseModel)
    and m.__module__ == ai_schema.__name__
    and not m.__name__.startswith("_")
]


class Tiny(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str


def png(w: int, h: int) -> bytes:
    """Just the PNG signature and IHDR: enough for the size estimate, and distinct per size."""
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", w, h) + b"\x08\x02\x00\x00\x00"


PNG = png(100, 100)


def run[R](coro: Coroutine[Any, Any, R]) -> R:
    return asyncio.run(coro)


# --- Claude mock -------------------------------------------------------------------------


class MockAnthropic:
    def __init__(self) -> None:
        self.stop_reason = "end_turn"
        self.usage = (10, 5, 0)  # input, output, cache read
        self.text: str | None = '{"answer": "ok"}'
        self.content: list[dict[str, Any]] | None = None  # overrides `text` when set
        self.iterations: list[dict[str, Any]] | None = None  # usage.iterations when set
        self.status = 200
        self.model = "claude-opus-5-5"
        self.raise_connect = False
        self.last_kwargs: dict[str, Any] = {}
        self.last_headers: httpx2.Headers | None = None
        self.client = anthropic.AsyncAnthropic(
            api_key="test-key",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle)),
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.last_kwargs = json.loads(request.content)
        self.last_headers = request.headers
        if self.raise_connect:
            raise httpx2.ConnectError("down", request=request)
        if self.status != 200:
            err = {"type": "error", "error": {"type": "api_error", "message": "x"}}
            return httpx2.Response(self.status, json=err)
        inp, out, cached = self.usage
        content = [] if self.text is None else [{"type": "text", "text": self.text}]
        if self.content is not None:
            content = self.content
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": self.model,
                "content": content,
                "stop_reason": self.stop_reason,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": inp,
                    "output_tokens": out,
                    "cache_read_input_tokens": cached,
                    "cache_creation_input_tokens": 0,
                    "iterations": self.iterations,
                },
            },
        )


@pytest.fixture
def mock_anthropic() -> MockAnthropic:
    return MockAnthropic()


@pytest.fixture
def settings() -> Settings:
    return Settings(LLM_PROVIDER="claude")


def claude(settings: Settings, mock: MockAnthropic) -> ClaudeProvider:
    return ClaudeProvider(settings, client=mock.client)


# --- shared --------------------------------------------------------------------------------


def test_inline_refs_removes_defs() -> None:
    out = inline_refs(InvoiceExtraction.model_json_schema())
    assert "$defs" not in json.dumps(out) and "$ref" not in json.dumps(out)
    assert out["properties"]["fields"]["properties"]["total"]["properties"]["value"]


def test_private_mode_never_builds_cloud_provider() -> None:
    with pytest.raises(ValueError):
        Settings(PRIVATE_MODE=True, LLM_PROVIDER="claude")
    assert get_provider(Settings(PRIVATE_MODE=True, LLM_PROVIDER="local")).name == "local"
    tampered = Settings(PRIVATE_MODE=True, LLM_PROVIDER="local")
    tampered.LLM_PROVIDER = "claude"  # settings are mutable; the factory checks again
    with pytest.raises(ValueError):
        get_provider(tampered)


def test_error_codes() -> None:
    assert LLMRefused().code == "llm_refused" and isinstance(LLMRefused(), PermanentError)
    assert LLMInvalidOutput().code == "llm_invalid_output"
    assert isinstance(LLMInvalidOutput(), TransientError)
    overflow = LLMContextOverflow(estimate=40000, limit=32768)
    assert isinstance(overflow, TransientError) and overflow.code == "llm_context_overflow"
    assert overflow.estimate == 40000


def test_fake_llm_scripts_results_and_records_calls() -> None:
    fake = FakeLLM({"extract": [Tiny(answer="a"), LLMInvalidOutput()]})
    r = run(fake.complete(stage="extract", system="S", text="T", schema=Tiny))
    assert r.parsed.answer == "a" and fake.calls[0]["stage"] == "extract"
    with pytest.raises(LLMInvalidOutput):
        run(fake.complete(stage="extract", system="S", text="T", schema=Tiny))


# --- Claude ---------------------------------------------------------------------------------


def test_claude_request_shape(settings: Settings, mock_anthropic: MockAnthropic) -> None:
    run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", images=[PNG], schema=Tiny
        )
    )
    kw = mock_anthropic.last_kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["output_config"]["effort"] == "medium"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "top_k", "tool_choice", "thinking"} & kw.keys()
    assert "budget_tokens" not in json.dumps(kw)
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert [b["type"] for b in kw["messages"][0]["content"]] == ["image", "text"]
    assert kw["messages"][0]["content"][0]["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(PNG).decode(),
    }
    assert kw["max_tokens"] == 16000
    assert kw["fallbacks"] == "default"
    assert mock_anthropic.last_headers is not None
    assert "server-side-fallback-2026-07-01" in mock_anthropic.last_headers["anthropic-beta"]
    assert "inference_geo" not in kw


def test_claude_uses_stage_model_effort_and_geo(mock_anthropic: MockAnthropic) -> None:
    s = Settings(
        LLM_PROVIDER="claude",
        LLM_MODEL_VERIFY="claude-sonnet-5-5",
        LLM_EFFORT="high",
        ANTHROPIC_INFERENCE_GEO="us",
    )
    run(claude(s, mock_anthropic).complete(stage="verify", system="S", text="T", schema=Tiny))
    kw = mock_anthropic.last_kwargs
    assert kw["model"] == "claude-sonnet-5-5" and kw["output_config"]["effort"] == "high"
    assert kw["inference_geo"] == "us"


def test_claude_refusal_and_truncation(settings: Settings, mock_anthropic: MockAnthropic) -> None:
    p = claude(settings, mock_anthropic)
    mock_anthropic.stop_reason, mock_anthropic.text = "refusal", None
    with pytest.raises(LLMRefused):
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    # Mid-output refusal: partial JSON in content. Still a refusal, not invalid output.
    mock_anthropic.text = '{"ans'
    with pytest.raises(LLMRefused):
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    mock_anthropic.stop_reason = "max_tokens"
    with pytest.raises(LLMInvalidOutput):
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    mock_anthropic.stop_reason, mock_anthropic.text = "end_turn", '{"answer": 3}'
    with pytest.raises(LLMInvalidOutput):
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))


def test_claude_cost_is_computed(settings: Settings, mock_anthropic: MockAnthropic) -> None:
    mock_anthropic.usage = (1000, 500, 0)  # 1000*4/1e6 + 500*20/1e6
    r = run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", schema=Tiny
        )
    )
    assert r.cost_usd == Decimal("0.014")
    assert (r.parsed, r.input_tokens, r.output_tokens) == (Tiny(answer="ok"), 1000, 500)
    assert r.model == "claude-opus-5-5" and r.latency_ms >= 0
    mock_anthropic.usage = (0, 0, 1000)  # cache reads at 0.20/MTok
    r = run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", schema=Tiny
        )
    )
    assert r.cost_usd == Decimal("0.0002") and r.cache_read_tokens == 1000


def test_claude_cost_follows_the_serving_model(
    settings: Settings, mock_anthropic: MockAnthropic
) -> None:
    mock_anthropic.usage = (1000, 0, 0)
    mock_anthropic.model = "claude-opus-4-8"  # served by the server-side fallback
    # Non-streaming fallback: a `fallback` block, then the answering model's text.
    mock_anthropic.content = [
        {"type": "text", "text": '{"ans'},  # defensive: anything before the boundary is ignored
        {
            "type": "fallback",
            "from": {"model": "claude-opus-5-5"},
            "to": {"model": "claude-opus-4-8"},
        },
        {"type": "text", "text": '{"answer": "rescued"}'},
    ]
    r = run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", schema=Tiny
        )
    )
    assert r.model == "claude-opus-4-8" and r.cost_usd == Decimal("0.005")
    assert r.parsed == Tiny(answer="rescued")
    mock_anthropic.model = "claude-unknown-9"  # not in the price table: no guess
    r = run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", schema=Tiny
        )
    )
    assert r.cost_usd is None


@pytest.mark.parametrize(
    ("status", "exc", "code"),
    [
        (429, TransientError, "llm_rate_limited"),
        (529, TransientError, "llm_unavailable"),
        (500, TransientError, "llm_unavailable"),
        (400, PermanentError, "llm_bad_request"),
        (401, PermanentError, "llm_auth"),  # SDK AuthenticationError
        (403, PermanentError, "llm_auth"),  # SDK PermissionDeniedError
        (404, PermanentError, "llm_bad_request"),
        (408, TransientError, "llm_unavailable"),
        (409, TransientError, "llm_unavailable"),
    ],
)
def test_claude_http_errors_are_typed(
    settings: Settings,
    mock_anthropic: MockAnthropic,
    status: int,
    exc: type[Exception],
    code: str,
) -> None:
    mock_anthropic.status = status
    with pytest.raises(exc) as e:
        run(
            claude(settings, mock_anthropic).complete(
                stage="extract", system="S", text="T", schema=Tiny
            )
        )
    assert e.value.code == code  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("status", "sdk_exc"),
    [(401, anthropic.AuthenticationError), (403, anthropic.PermissionDeniedError)],
)
def test_claude_bad_key_is_llm_auth_not_too_long(
    settings: Settings,
    mock_anthropic: MockAnthropic,
    status: int,
    sdk_exc: type[Exception],
) -> None:
    # A rejected key used to fall through to llm_bad_request ("document is too long").
    mock_anthropic.status = status
    with pytest.raises(PermanentError) as e:
        run(
            claude(settings, mock_anthropic).complete(
                stage="extract", system="S", text="T", schema=Tiny
            )
        )
    assert e.value.code == "llm_auth"
    assert isinstance(e.value.__cause__, sdk_exc)


def test_claude_connection_error_is_transient(
    settings: Settings, mock_anthropic: MockAnthropic
) -> None:
    mock_anthropic.raise_connect = True
    with pytest.raises(TransientError):
        run(
            claude(settings, mock_anthropic).complete(
                stage="extract", system="S", text="T", schema=Tiny
            )
        )


def test_claude_reads_api_key_from_file(tmp_path: Path) -> None:
    key = tmp_path / "anthropic_api_key"
    key.write_text("sk-from-file\n")
    p = ClaudeProvider(Settings(LLM_PROVIDER="claude", ANTHROPIC_API_KEY_FILE=key))
    assert p.get_client().api_key == "sk-from-file"


@pytest.mark.parametrize("key_file", ["missing", "empty"])  # empty: `make secrets` in local mode
@pytest.mark.parametrize("config_dir_set", [False, True])
def test_claude_without_credentials_is_permanent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_dir_set: bool, key_file: str
) -> None:
    for var in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_IDENTITY_TOKEN",
        "ANTHROPIC_IDENTITY_TOKEN_FILE",
    ):
        monkeypatch.delenv(var, raising=False)
    # Unset: an empty home, so no `ant auth login` profile (SDK raises a bare TypeError).
    # Set to an empty dir: the SDK insists on a profile there (raises CredentialsError).
    monkeypatch.delenv("ANTHROPIC_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    if config_dir_set:
        monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    if key_file == "empty":
        (tmp_path / key_file).write_text("\n")
    s = Settings(LLM_PROVIDER="claude", ANTHROPIC_API_KEY_FILE=tmp_path / key_file)
    with pytest.raises(PermanentError) as e:
        run(ClaudeProvider(s).complete(stage="extract", system="S", text="T", schema=Tiny))
    assert e.value.code == "llm_no_credentials"


def test_claude_cost_sums_fallback_iterations(
    settings: Settings, mock_anthropic: MockAnthropic
) -> None:
    # Declined hop on Opus 5.5 (message, model omitted = the requested model), then Opus 4.8.
    mock_anthropic.model = "claude-opus-4-8"
    mock_anthropic.usage = (2000, 300, 0)  # top-level totals; ignored when iterations exist
    mock_anthropic.iterations = [
        {
            "type": "message",
            "input_tokens": 1000,
            "output_tokens": 100,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
        {
            "type": "fallback_message",
            "model": "claude-opus-4-8",
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    ]
    r = run(
        claude(settings, mock_anthropic).complete(
            stage="extract", system="S", text="T", schema=Tiny
        )
    )
    # 1000*4 + 100*20 (Opus 5.5) + 1000*5 + 200*25 (Opus 4.8), per million
    assert r.cost_usd == Decimal("0.016")


# --- local ----------------------------------------------------------------------------------


class MockVllm:
    def __init__(
        self,
        content: str | None = '{"answer": "ok"}',
        finish: str = "stop",
        status: int = 200,
        body: str = "",
    ) -> None:
        self.content, self.finish, self.status, self.body = content, finish, status, body
        self.calls = 0
        self.last_json: dict[str, Any] = {}
        self.transport = httpx2.MockTransport(self._handle)

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        assert request.url.path == "/v1/chat/completions"
        self.last_json = json.loads(request.content)
        if self.status != 200:
            return httpx2.Response(self.status, text=self.body)
        return httpx2.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "model": self.last_json["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": self.finish,
                        "message": {"role": "assistant", "content": self.content},
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 7, "total_tokens": 127},
            },
        )


def local(mock: MockVllm) -> LocalProvider:
    return LocalProvider(Settings(LLM_PROVIDER="local"), transport=mock.transport)


def test_local_request_shape() -> None:
    mock = MockVllm()
    r = run(local(mock).complete(stage="extract", system="S", text="T", schema=Tiny))
    body = mock.last_json
    assert body["response_format"]["type"] == "json_schema"
    assert "schema" in body["response_format"]["json_schema"]
    assert body["response_format"]["json_schema"]["strict"] is True
    assert "$defs" not in json.dumps(body) and body["chat_template_kwargs"] == {
        "enable_thinking": False
    }
    assert body["model"] == "Qwen/Qwen3.5-9B" and body["temperature"] == 0
    assert body["messages"][0] == {"role": "system", "content": "S"}
    assert r.parsed == Tiny(answer="ok") and r.cost_usd is None
    assert (r.input_tokens, r.output_tokens, r.images_dropped) == (120, 7, 0)


@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
def test_local_response_format_never_carries_refs(model: type[BaseModel]) -> None:
    rf = response_format(model)
    assert rf["json_schema"]["name"] == model.__name__
    assert "$ref" not in json.dumps(rf) and "$defs" not in json.dumps(rf)


def test_local_max_tokens_scales_with_expected_items() -> None:
    mock = MockVllm()
    text = "\n".join(f"line {i}" for i in range(10))
    run(local(mock).complete(stage="extract", system="S", text=text, schema=Tiny))
    assert mock.last_json["max_tokens"] == 400 + 60 * 10  # default: one item per input line
    run(local(mock).complete(stage="extract", system="S", text=text, schema=Tiny, expected_items=3))
    assert mock.last_json["max_tokens"] == 400 + 60 * 3


def test_local_max_tokens_capped_by_remaining_context() -> None:
    mock = MockVllm()
    text = "x" * int(CHARS_PER_TOKEN * (MAX_MODEL_LEN - 1000))  # ~1000 tokens of context left
    run(
        local(mock).complete(stage="extract", system="", text=text, schema=Tiny, expected_items=500)
    )
    assert 400 <= mock.last_json["max_tokens"] < 1000


def test_local_context_overflow_is_typed_and_sends_nothing() -> None:
    mock = MockVllm()
    with pytest.raises(LLMContextOverflow) as e:
        run(
            local(mock).complete(
                stage="extract",
                system="S",
                text="x" * int(CHARS_PER_TOKEN * MAX_MODEL_LEN),
                schema=Tiny,
            )
        )
    assert mock.calls == 0 and e.value.estimate > MAX_MODEL_LEN and e.value.limit == MAX_MODEL_LEN


def test_local_server_context_rejection_is_overflow() -> None:
    mock = MockVllm(
        status=400,
        body='{"error": {"message": "This model\'s maximum context '
        'length is 32768 tokens. However, you requested 40000"}}',
    )
    with pytest.raises(LLMContextOverflow):
        run(local(mock).complete(stage="extract", system="S", text="T", schema=Tiny))


def test_local_images_capped_in_page_order() -> None:
    mock = MockVllm()
    pages = [png(100 + i, 100) for i in range(6)]
    r = run(local(mock).complete(stage="extract", system="S", text="T", images=pages, schema=Tiny))
    parts = mock.last_json["messages"][1]["content"]
    urls = [p["image_url"]["url"] for p in parts if p["type"] == "image_url"]
    assert urls == [
        f"data:image/png;base64,{base64.b64encode(p).decode()}" for p in pages[:MAX_IMAGES]
    ]
    assert parts[-1] == {"type": "text", "text": "T"} and r.images_dropped == 2


def test_image_token_estimate() -> None:
    # Qwen3.5 preprocessor: 16 px patches merged 2x2 -> one token per 32x32 px.
    assert image_tokens(png(1240, 1754)) == 39 * 55 + 2  # A4 at 150 dpi
    assert image_tokens(b"\xff\xd8 not a png") == 3000


def test_local_invalid_json_retries_once_then_fails() -> None:
    mock = MockVllm(content='{"answer": ')
    with pytest.raises(LLMInvalidOutput):
        run(local(mock).complete(stage="extract", system="S", text="T", schema=Tiny))
    assert mock.calls == 2


def test_local_validates_dates_after_decoding() -> None:
    # xgrammar may not enforce `format`/`pattern`; Pydantic does, after decoding.
    mock = MockVllm(content='{"raw_text": "45/13/2026", "evidence": [], "value": "2026-13-45"}')
    with pytest.raises(LLMInvalidOutput):
        run(local(mock).complete(stage="extract", system="S", text="T", schema=DateField))


def test_local_length_stop_is_invalid_without_retry() -> None:
    mock = MockVllm(content='{"answer": "o', finish="length")
    with pytest.raises(LLMInvalidOutput):
        run(local(mock).complete(stage="extract", system="S", text="T", schema=Tiny))
    assert mock.calls == 1


def test_local_length_after_context_cap_is_overflow() -> None:
    # max_tokens had to be cut below what the items need: degrade (Task 13), don't retry.
    mock = MockVllm(content='{"answer": "o', finish="length")
    text = "x" * int(CHARS_PER_TOKEN * (MAX_MODEL_LEN - 1000))
    with pytest.raises(LLMContextOverflow):
        run(
            local(mock).complete(
                stage="extract", system="", text=text, schema=Tiny, expected_items=500
            )
        )
    assert mock.calls == 1


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [{"index": 0}]}])
def test_local_malformed_200_is_transient(payload: dict[str, Any]) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=payload)

    p = LocalProvider(Settings(LLM_PROVIDER="local"), transport=httpx2.MockTransport(handle))
    with pytest.raises(TransientError) as e:
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    assert e.value.code == "llm_unavailable"


def test_local_sends_jpeg_as_jpeg() -> None:
    mock = MockVllm()
    jpeg = b"\xff\xd8\xff\xe0 jfif"
    run(local(mock).complete(stage="extract", system="S", text="T", images=[jpeg], schema=Tiny))
    url = mock.last_json["messages"][1]["content"][0]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")


def test_local_empty_content_is_invalid() -> None:
    with pytest.raises(LLMInvalidOutput):
        run(
            local(MockVllm(content=None)).complete(
                stage="extract", system="S", text="T", schema=Tiny
            )
        )


@pytest.mark.parametrize(("status", "exc"), [(503, TransientError), (422, PermanentError)])
def test_local_http_errors_are_typed(status: int, exc: type[Exception]) -> None:
    with pytest.raises(exc):
        run(
            local(MockVllm(status=status)).complete(
                stage="extract", system="S", text="T", schema=Tiny
            )
        )


def test_local_connection_error_is_transient() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    p = LocalProvider(Settings(LLM_PROVIDER="local"), transport=httpx2.MockTransport(down))
    with pytest.raises(TransientError):
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))


@pytest.mark.parametrize("key", [None, "sk-hosted"])
def test_local_bearer_key_only_when_key_file_set(tmp_path: Path, key: str | None) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return MockVllm().transport.handle_request(request)

    key_file = None
    if key:
        key_file = tmp_path / "qwen4_api_key"
        key_file.write_text(key + "\n")
    s = Settings(LLM_PROVIDER="local", LOCAL_LLM_API_KEY_FILE=key_file)
    p = LocalProvider(s, transport=httpx2.MockTransport(handle))
    run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    assert seen[0].headers.get("authorization") == (f"Bearer {key}" if key else None)


def _raising(exc: type[httpx2.TransportError]) -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        raise exc("x", request=request)

    return httpx2.MockTransport(handle)


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (httpx2.ReadTimeout, "llm_timeout"),
        (httpx2.WriteTimeout, "llm_timeout"),
        (httpx2.PoolTimeout, "llm_timeout"),
        (httpx2.ConnectTimeout, "llm_unavailable"),  # never reached the server: down, not slow
        (httpx2.ConnectError, "llm_unavailable"),
    ],
)
def test_local_timeouts_are_llm_timeout(exc: type[httpx2.TransportError], code: str) -> None:
    p = LocalProvider(Settings(LLM_PROVIDER="local"), transport=_raising(exc))
    with pytest.raises(TransientError) as e:
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    assert e.value.code == code


@pytest.mark.parametrize(
    ("exc", "code"),
    [(httpx2.ReadTimeout, "llm_timeout"), (httpx2.ConnectError, "llm_unavailable")],
)
def test_claude_sdk_timeout_is_llm_timeout(exc: type[httpx2.TransportError], code: str) -> None:
    client = anthropic.AsyncAnthropic(
        api_key="test-key", max_retries=0, http_client=httpx2.AsyncClient(transport=_raising(exc))
    )
    p = ClaudeProvider(Settings(LLM_PROVIDER="claude"), client=client)
    with pytest.raises(TransientError) as e:  # ReadTimeout reaches us as anthropic.APITimeoutError
        run(p.complete(stage="extract", system="S", text="T", schema=Tiny))
    assert e.value.code == code


def test_compose_serves_what_the_local_provider_assumes() -> None:
    svc = (REPO / "compose.gpu.yaml").read_text().split("\n  vllm-llm:", 1)[1].split("\n  ocr:")[0]
    assert re.search(rf"--max-model-len\W+{MAX_MODEL_LEN}\b", svc)
    assert f'\\"image\\":{MAX_IMAGES}' in svc or f'"image":{MAX_IMAGES}' in svc
    assert '"disable_any_whitespace":true' in svc.replace('\\"', '"')


# --- real servers (not run by `make test`) ----------------------------------------------------


@pytest.mark.live
def test_live_claude_tiny_schema() -> None:
    s = Settings(LLM_PROVIDER="claude")
    if not (s.ANTHROPIC_API_KEY_FILE.is_file() or os.environ.get("ANTHROPIC_API_KEY")):
        pytest.skip("no Anthropic key")
    r = run(
        ClaudeProvider(s).complete(
            stage="extract", system="Answer in JSON.", text="Say ok.", schema=Tiny
        )
    )
    assert r.parsed.answer and r.cost_usd is not None and r.cost_usd > 0


@pytest.mark.gpu
def test_gpu_local_tiny_schema() -> None:
    base = os.environ.get("LOCAL_LLM_BASE_URL")  # e.g. http://127.0.0.1:8000 with a port mapped
    if not base:
        pytest.skip("set LOCAL_LLM_BASE_URL to a running vllm-llm")
    r = run(
        LocalProvider(Settings(LLM_PROVIDER="local", LOCAL_LLM_BASE_URL=base)).complete(
            stage="extract", system="Answer in JSON.", text="Say ok.", schema=Tiny, expected_items=1
        )
    )
    assert r.parsed.answer and r.cost_usd is None and r.output_tokens > 0
