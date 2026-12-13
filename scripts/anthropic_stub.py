"""Anthropic-compatible test stub: lets the Claude provider (ai/claude.py) run end to end without
the real Claude API. A TEST TOOL, never part of the product. Point the worker at it with
ANTHROPIC_BASE_URL=http://<stub>:8080 and any dummy ANTHROPIC_API_KEY.

POST /v1/messages accepts the request exactly as the anthropic SDK sends it and forwards it:
  STUB_UPSTREAM=openrouter  OpenRouter's Anthropic Messages endpoint, near pass-through: only
                            `fallbacks` and `inference_geo` (Anthropic-only) are dropped and the
                            model swapped. Key read from STUB_KEY_FILE at startup, never logged.
  STUB_UPSTREAM=openai      any OpenAI-compatible chat/completions server (local vLLM by default):
                            system+messages -> chat messages, images -> data URIs,
                            output_config.format.schema -> response_format json_schema with
                            $defs/$ref inlined (vLLM's xgrammar wants a flat schema), thinking
                            off and temperature 0, as ai/local.py sends them.
STUB_MODEL is the upstream model id. The reply's `model` echoes the requested Claude id so the
provider's price table applies (the cost figure is then notional Claude pricing); the real
upstream model is in the log line and the `x-stub-upstream-model` header.

Fault injection (POST /_fault {"mode": ...}, from inside the network only):
  "401"           every call answers an Anthropic-shaped 401 authentication_error
  "refusal_once"  the next call answers stop_reason "refusal", then back to normal
  "none"          normal
STUB_MAX_UPSTREAM caps forwarded calls (free tiers count requests); over it, 400 to the caller.

Run: python scripts/anthropic_stub.py  (needs aiohttp; the docintel-core image has it)
"""

import json
import logging
import os
import pathlib
import uuid

from aiohttp import ClientSession, ClientTimeout, web

from docintel.ai.provider import inline_refs  # the stub runs in the docintel-core image

UPSTREAM = os.environ.get("STUB_UPSTREAM", "openai")
BASE = os.environ.get(
    "STUB_UPSTREAM_URL",
    "https://openrouter.ai/api/v1" if UPSTREAM == "openrouter" else "http://vllm-llm:8000/v1",
)
MODEL = os.environ.get("STUB_MODEL", "Qwen/Qwen3.5-9B")
KEY_FILE = os.environ.get("STUB_KEY_FILE", "")
KEY = pathlib.Path(KEY_FILE).read_text().strip() if KEY_FILE else "none"
MAX_UPSTREAM = int(os.environ.get("STUB_MAX_UPSTREAM", "1000000"))
log = logging.getLogger("stub")
state = {"fault": "none", "upstream_calls": 0}


def _err(status: int, kind: str, msg: str) -> web.Response:
    return web.json_response(
        {"type": "error", "error": {"type": kind, "message": msg}}, status=status
    )


def _message(model: str, content: list, stop: str, tin: int, tout: int) -> dict:
    return {
        "id": f"msg_stub_{uuid.uuid4().hex[:16]}", "type": "message", "role": "assistant",
        "model": model, "content": content, "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": tin, "output_tokens": tout},
    }  # fmt: skip


def to_openai(body: dict) -> dict:
    """Anthropic Messages body -> OpenAI chat/completions body."""

    def part(b: dict) -> dict:
        if b["type"] == "image":
            src = b["source"]
            url = f"data:{src['media_type']};base64,{src['data']}"
            return {"type": "image_url", "image_url": {"url": url}}
        return {"type": "text", "text": b["text"]}

    system = body.get("system") or []
    if isinstance(system, list):
        system = "\n\n".join(b["text"] for b in system)
    msgs = [{"role": "system", "content": system}] if system else []
    for m in body["messages"]:
        c = m["content"]
        msgs.append(
            {"role": m["role"], "content": c if isinstance(c, str) else [part(b) for b in c]}
        )
    out = {
        "model": MODEL, "messages": msgs, "max_tokens": body.get("max_tokens", 4096),
        "chat_template_kwargs": {"enable_thinking": False}, "temperature": 0,  # as ai/local.py
    }  # fmt: skip
    fmt = (body.get("output_config") or {}).get("format")
    if fmt and fmt.get("type") == "json_schema":
        schema = {"name": "output", "strict": True, "schema": inline_refs(fmt["schema"])}
        out["response_format"] = {"type": "json_schema", "json_schema": schema}
    return out


def from_openai(resp: dict, model: str) -> dict:
    choice = resp["choices"][0]
    stop = {"stop": "end_turn", "length": "max_tokens"}.get(choice.get("finish_reason"), "end_turn")
    usage = resp.get("usage") or {}
    text = choice["message"].get("content") or ""
    return _message(model, [{"type": "text", "text": text}], stop,
                    usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))  # fmt: skip


async def messages(request: web.Request) -> web.Response:
    body = await request.json()
    requested = body.get("model", "")
    if state["fault"] == "401":
        log.info("fault 401 for %s", requested)
        return _err(401, "authentication_error", "invalid x-api-key (stub fault)")
    if state["fault"] == "refusal_once":
        state["fault"] = "none"
        log.info("fault refusal for %s", requested)
        return web.json_response(_message(requested, [], "refusal", 10, 0))
    if state["upstream_calls"] >= MAX_UPSTREAM:
        return _err(400, "invalid_request_error", "stub upstream call cap reached")
    state["upstream_calls"] += 1
    session: ClientSession = request.app["session"]
    if UPSTREAM == "openrouter":
        body = {k: v for k, v in body.items() if k not in ("fallbacks", "inference_geo")}
        body["model"] = MODEL
        url, headers = f"{BASE}/messages", {"x-api-key": KEY, "anthropic-version": "2023-06-01"}
    else:
        body = to_openai(body)
        url, headers = f"{BASE}/chat/completions", {"Authorization": f"Bearer {KEY}"}
    async with session.post(url, json=body, headers=headers) as r:
        status, data = r.status, await r.json(content_type=None)
    if status != 200:  # pass the upstream status through: the SDK maps 429/5xx/4xx itself
        msg = json.dumps(data)[:300] if isinstance(data, dict) else str(data)[:300]
        log.info("upstream %s call=%d status=%d %s", MODEL, state["upstream_calls"], status, msg)
        kind = "rate_limit_error" if status == 429 else "api_error"
        return _err(status, kind, f"upstream {status}: {msg}")
    out = data if UPSTREAM == "openrouter" else from_openai(data, requested)
    usage = out.get("usage") or {}
    log.info("upstream %s call=%d in=%s out=%s cost=%s stop=%s", data.get("model", MODEL),
             state["upstream_calls"], usage.get("input_tokens"), usage.get("output_tokens"),
             usage.get("cost"), out.get("stop_reason"))  # fmt: skip
    served = out.get("model", MODEL)
    out["model"] = requested  # the provider prices by response.model (see module docstring)
    return web.json_response(out, headers={"x-stub-upstream-model": served})


async def fault(request: web.Request) -> web.Response:
    mode = (await request.json())["mode"]
    if mode not in ("none", "401", "refusal_once"):
        raise web.HTTPBadRequest(text="mode: none | 401 | refusal_once")
    state["fault"] = mode
    return web.json_response(state)


async def status(_: web.Request) -> web.Response:
    return web.json_response(state)


async def _session(app: web.Application):  # type: ignore[no-untyped-def]
    app["session"] = ClientSession(timeout=ClientTimeout(total=600))
    yield
    await app["session"].close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)  # no request lines
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.cleanup_ctx.append(_session)
    app.router.add_post("/v1/messages", messages)
    app.router.add_post("/_fault", fault)
    app.router.add_get("/_status", status)
    log.info("stub: upstream=%s model=%s", UPSTREAM, MODEL)
    port = int(os.environ.get("STUB_PORT", "8080"))
    web.run_app(app, host="0.0.0.0", port=port, print=None)  # noqa: S104 (container network)


if __name__ == "__main__":
    main()
