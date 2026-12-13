"""Task 8b / ruling R21 probe: Task 1's spec-shaped Qwen3.5-9B request, repeated.

Request = Task 1's load.py (docs/stack-verification.md §4 "Spec-shaped load"): 6 pages x 60 numbered lines of text,
A4 150-dpi page images, nested json_schema with maxItems 20, "first 20 items only". Changes per R19: 4 images
(cap), temperature 0, max_tokens = 60 * 20 expected items + 400 = 1600. The whitespace restriction is a SERVER flag
in vLLM 0.35 (--structured-outputs-config '{"backend":"xgrammar","disable_any_whitespace":true}'); reading the 0.35
source, the xgrammar and guidance backends take it from the server config only (the request-level field of the same
name was not tested), so nothing in the request sets it.

  python llm_probe.py <label> <calls> <concurrency> [--task1] [--vary [--vary-img]] [--pattern]   (--task1: Task 1's exact request: 8 images,
                                                                 max_tokens 2500, server-default sampling)
Raw outputs are written to /tmp/t8b/llm-<label>/NN.json; a summary line per call and a total line are printed.
"""
import base64
import concurrent.futures as cf
import io
import json
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

URL = "http://127.0.0.1:58001/v1/chat/completions"
label, calls, conc = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
task1 = "--task1" in sys.argv
out_dir = Path(f"/tmp/t8b/llm-{label}")
out_dir.mkdir(parents=True, exist_ok=True)


def page_png(p: int, u: float = 12.5) -> str:
    img = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(img); f = ImageFont.load_default(size=22)
    for n in range(1, 61):
        d.text((60, 20 + n * 27), f"Line {n} page {p}: Widget-{p}{n:02d} qty {n} x {u:.2f} = {n*u:.2f} EUR", fill="black", font=f)
    b = io.BytesIO(); img.save(b, "PNG"); return base64.b64encode(b.getvalue()).decode()


vary = "--vary" in sys.argv  # per-call different prices in the text, so 30 calls are not 30 copies of one greedy decode
vary_img = "--vary-img" in sys.argv  # with --vary: page images show the same per-call prices (no text/image conflict)
pattern = "--pattern" in sys.argv  # amount/total must look like a number (schema "pattern")


def unit(i: int) -> float:
    return 12.5 + (i * 0.37 if vary else 0)


def text_lines(i: int) -> str:
    u = unit(i)
    return "\n".join(f"p{p}l{n} Widget-{p}{n:02d} qty {n} x {u:.2f} = {n*u:.2f} EUR" for p in range(1, 7) for n in range(1, 61))
schema = {"type": "object", "additionalProperties": False, "required": ["invoice_number", "total", "line_items"],
  "properties": {"invoice_number": {"type": ["string", "null"]}, "total": {"type": ["string", "null"]},
   "line_items": {"type": "array", "maxItems": 20, "items": {"type": "object", "additionalProperties": False,
     "required": ["description", "amount", "source_lines"], "properties": {"description": {"type": "string"},
     "amount": {"type": "string"}, "source_lines": {"type": "array", "items": {"type": "string"}}}}}}}
n_img = 8 if task1 else 4
images = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + page_png(p)}} for p in range(1, n_img + 1)]
if pattern:
    num = {"type": "string", "pattern": r"^-?[0-9][0-9.,]*( [A-Z]{3})?$"}
    schema["properties"]["line_items"]["items"]["properties"]["amount"] = num
    schema["properties"]["total"] = {"anyOf": [num, {"type": "null"}]}


def body(i: int) -> bytes:
    imgs = images if not vary_img else [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + page_png(p, unit(i))}}
                                         for p in range(1, n_img + 1)]
    content = [{"type": "text", "text": "Extract the invoice from these numbered lines (first 20 items only):\n" + text_lines(i)}]
    return json.dumps(dict(req, messages=[{"role": "user", "content": content + imgs}])).encode()


req = {"model": "Qwen/Qwen3.5-9B",
       "max_tokens": 2500 if task1 else 60 * 20 + 400,
       "chat_template_kwargs": {"enable_thinking": False},
       "response_format": {"type": "json_schema", "json_schema": {"name": "invoice", "strict": True, "schema": schema}}}
if not task1:
    req["temperature"] = 0


def call(i: int) -> dict:
    t = time.perf_counter()
    try:
        r = json.load(urllib.request.urlopen(urllib.request.Request(URL, body(i), {"content-type": "application/json"}), timeout=900))
    except urllib.error.HTTPError as e:
        return dict(i=i, error=e.read().decode()[:300], sec=time.perf_counter() - t)
    sec = time.perf_counter() - t
    c = r["choices"][0]
    txt = c["message"]["content"] or ""
    (out_dir / f"{i:02d}.json").write_text(json.dumps(r))
    try:
        items = len(json.loads(txt)["line_items"]); valid = True
    except (json.JSONDecodeError, KeyError, TypeError):
        items, valid = None, False
    correct = None
    if valid:  # every item has the right description and amount (n * unit price)
        li = json.loads(txt)["line_items"]
        amt = lambda a: float(m.group().replace(",", "")) if (m := re.search(r"[0-9][0-9.,]*", a)) else None
        correct = len(li) == 20 and all(it["description"] == f"Widget-1{n:02d}" and amt(it["amount"]) is not None
                                        and abs(amt(it["amount"]) - round(n * unit(i), 2)) < 0.006 for n, it in enumerate(li, 1))
    return dict(i=i, finish=c["finish_reason"], valid=valid, correct=correct, items=items, prompt=r["usage"]["prompt_tokens"],
                completion=r["usage"]["completion_tokens"], newlines=txt.count("\n"), spaces=txt.count(" "), sec=sec)


t0 = time.perf_counter()
with cf.ThreadPoolExecutor(conc) as ex:
    res = list(ex.map(call, range(calls)))
wall = time.perf_counter() - t0
for r in res:
    print(json.dumps(r))
ok = [r for r in res if r.get("finish") == "stop" and r.get("valid")]
lat = sorted(r["sec"] for r in res)
import hashlib
outs = [json.loads((out_dir / f"{r['i']:02d}.json").read_text())["choices"][0]["message"]["content"] for r in res if "error" not in r]
print(json.dumps(dict(label=label, distinct_outputs=len({hashlib.sha1((o or "").encode()).hexdigest() for o in outs}), calls=calls, conc=conc, task1=task1, first_attempt_ok=len(ok), correct=sum(bool(r.get("correct")) for r in res),
                      finish={f: sum(r.get("finish") == f for r in res) for f in {r.get("finish") for r in res}},
                      items={n: sum(r.get("items") == n for r in res) for n in {r.get("items") for r in res}},
                      p50=statistics.median(lat), p95=lat[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))],
                      wall=wall, calls_per_min=calls / wall * 60,
                      completion_tok_per_s=sum(r.get("completion", 0) for r in res) / wall)))
