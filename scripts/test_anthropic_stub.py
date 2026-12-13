"""Check of the stub's Anthropic <-> OpenAI translation (the openai upstream mode). Run:
docker run --rm -v "$PWD/scripts:/s:ro" --entrypoint python docintel-core:dev \
  /s/test_anthropic_stub.py"""
# ruff: noqa: S101

import json
import sys
from pathlib import Path

import anthropic

from docintel.ai.schema import InvoiceExtraction, SecondRead
from docintel.pipeline.segment import PairVerdict
from docintel.pipeline.sheets import SheetMapping
from docintel.pipeline.verify import _FIELD_MODEL
from docintel.search.smart import ParsedQuery

sys.path.insert(0, str(Path(__file__).parent))
from anthropic_stub import from_openai, to_openai

schema_fmt = {"type": "json_schema", "schema": {"type": "object"}}
body = {
    "model": "claude-opus-5-5", "max_tokens": 100,
    "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
    "messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAA"}},
        {"type": "text", "text": "doc"}]}],
    "output_config": {"effort": "medium", "format": schema_fmt},
    "fallbacks": "default",
}  # fmt: skip
out = to_openai(body)
assert out["messages"][0] == {"role": "system", "content": "sys"}
assert out["messages"][1]["content"][0]["image_url"]["url"] == "data:image/png;base64,AAA"
assert out["messages"][1]["content"][1] == {"type": "text", "text": "doc"}
assert out["response_format"]["json_schema"]["schema"] == {"type": "object"}
assert out["max_tokens"] == 100 and "fallbacks" not in out
assert out["chat_template_kwargs"] == {"enable_thinking": False} and out["temperature"] == 0

# Every schema the pipeline sends, as the SDK sends it, reaches vLLM flat (no $defs/$ref).
models = [InvoiceExtraction, SecondRead, PairVerdict, SheetMapping, ParsedQuery]
for m in [*models, *set(_FIELD_MODEL.values())]:
    sent = anthropic.transform_schema(m)
    fmt = {"type": "json_schema", "schema": sent}
    flat = to_openai({**body, "output_config": {"format": fmt}})["response_format"]
    text = json.dumps(flat["json_schema"]["schema"])
    assert "$ref" not in text and "$defs" not in text, m.__name__
    assert ("$defs" in sent) == (m in (InvoiceExtraction, SecondRead, SheetMapping)), m.__name__

resp = {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3}}  # fmt: skip
msg = from_openai(resp, "claude-opus-5-5")
assert msg["model"] == "claude-opus-5-5" and msg["stop_reason"] == "max_tokens"
assert msg["content"] == [{"type": "text", "text": "{}"}]
assert msg["usage"] == {"input_tokens": 7, "output_tokens": 3}
print("ok")
