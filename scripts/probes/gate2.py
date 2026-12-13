"""Reliability gate part 2 (ruling R33): the real extract prompt + schema through Task 10's LocalProvider.

Probe only; kept because it documents how gate2-report.md was measured. No product code is changed.
Each step needs a different venv (no single one has rapidocr, pypdfium2, datasets/scipy and docintel):

  E="env -u PYTHONPATH"
  $E eval/.venv/bin/python scripts/probes/gate2.py prep-cord            # CORD v2 VALIDATION 0-29 (eval loader)
  $E PYTHONPATH=services/ocr/src services/ocr/.venv/bin/python scripts/probes/gate2.py prep-ocr     # RapidOCR
  $E PYTHONPATH=services/parser/src services/parser/.venv/bin/python scripts/probes/gate2.py prep-text  # text layer
  $E PYTHONPATH=services/core/src services/core/.venv/bin/python scripts/probes/gate2.py run <label> <A|B|C> <conc>
  $E PYTHONPATH=. eval/.venv/bin/python scripts/probes/gate2.py score

Variants: A = server whitespace flag off, B = flag on, C = flag on + probe-only `pattern`s (money raw_text must
contain a digit; evidence items ^p[0-9]+l[0-9]+$). A/B differ only in the vLLM server flag; the client is identical.
Synth: even positions in SYNTH use clean.pdf's text layer (parser's render_pages, 300 dpi boxes, no images, as
EXTRACT_SEND_IMAGES=ocr_pages); odd positions use RapidOCR on scan*.png and send the stored PNGs (<= 4).
CORD: RapidOCR on the stored PNG, image sent.
"""
import asyncio
import contextvars
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "eval/results/probes/gate2-raw"
PREP = OUT / "prep"
BASE_URL = "http://127.0.0.1:58001"
SYNTH = ["0000", "0001", "0002", "0003", "0004", "0005", "0006", "0008", "0009", "0010", "0018", "0019", "0023",
         "0024", "0025", "0027", "0038", "0039", "0040", "0041", "0044", "0047", "0056", "0057", "0061", "0065",
         "0072", "0078", "0090", "0092", "0097", "0101", "0109", "0118", "0129", "0134", "0171", "0189", "0208",
         "0263"]  # dev split; 12 templates, 4 locales, 12 multi-page (4 of 3 pages, 2 of 4)
TEXT_LAYER = set(SYNTH[0::2])
N_CORD = 30
HEADER = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]
MONEY_HDR = {"subtotal", "tax", "total"}
LINE_ID = re.compile(r"^p\d+l\d+$")


def _scans(d: Path) -> list[Path]:
    return sorted(d.glob("scan*.png"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 1))


# ------------------------------------------------------------------ prep
def prep_cord() -> None:
    sys.path.insert(0, str(ROOT))
    from eval.datasets import cord

    PREP.mkdir(parents=True, exist_ok=True)
    samples = cord.load("validation", N_CORD, ROOT / "data")  # never the test split
    (PREP / "cord_truth.json").write_text(json.dumps({s.id: {"file": str(s.files[0]), "truth": s.truth} for s in samples}))
    print(len(samples), "CORD validation samples ->", PREP / "cord_truth.json")


def prep_ocr() -> None:
    from PIL import Image
    from ocr_svc.engines import RapidOcrEngine
    from ocr_svc.preprocess import fix_rotation

    eng = RapidOcrEngine()
    jobs = [(f"synth-{i}", _scans(ROOT / "data/synth" / i)) for i in SYNTH if i not in TEXT_LAYER]
    cord = json.loads((PREP / "cord_truth.json").read_text())
    jobs += [(f"cord-{k}", [Path(v["file"])]) for k, v in cord.items()]
    rot = PREP / "rotated"
    for doc, files in jobs:
        pages = []
        for no, f in enumerate(files, 1):
            img = Image.open(f).convert("RGB")
            t = time.monotonic()
            out, angle, spans = fix_rotation(img, eng)  # as services/ocr's /ocr does
            png = f
            if out is not img:
                rot.mkdir(exist_ok=True)
                png = rot / f"{doc}-{no}.png"
                out.save(png)
            pages.append({"page_no": no, "width": out.width, "height": out.height, "source": "ocr", "image": str(png),
                          "rotation": angle, "ocr_s": round(time.monotonic() - t, 3),
                          "spans": [s.model_dump() for s in spans]})
        (PREP / f"{doc}.json").write_text(json.dumps({"doc": doc, "pages": pages}))
        print(doc, len(pages), "pages", sum(len(p["spans"]) for p in pages), "spans")


def prep_text() -> None:
    import tempfile

    import pypdfium2 as pdfium
    from parser_svc.pdf import render_pages

    for i in sorted(TEXT_LAYER):
        pdf = ROOT / "data/synth" / i / "clean.pdf"
        n = len(pdfium.PdfDocument(pdf))
        with tempfile.TemporaryDirectory() as tmp:
            info = render_pages(pdf, 1, n, 300, Path(tmp), None)  # parser default dpi; limits unused there
        pages = []
        for p in info:
            assert not p["needs_ocr"], (i, p["reason"])
            pages.append({"page_no": p["page_no"], "width": p["width"], "height": p["height"], "source": "text_layer",
                          "image": None, "spans": p["spans"]})
        (PREP / f"synth-{i}.json").write_text(json.dumps({"doc": f"synth-{i}", "pages": pages}))
        print(i, n, "pages", sum(len(p["spans"]) for p in pages), "spans")


# ------------------------------------------------------------------ run (core venv)
def group_lines(spans, page_no):
    """Plan Task 9 interface (not in services/core yet): spans whose vertical ranges overlap by more than half the
    shorter height form one line; top to bottom, spans left to right; one space per 8 px of gap (min 1)."""
    from docintel.types import Line, Span

    def ratio(a, b) -> float:  # vertical overlap / shorter height
        return (min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])) / min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])

    rows: list[list] = []
    for sp in sorted((Span(**s) for s in spans), key=lambda s: (s.bbox[1] + s.bbox[3]) / 2):
        # compared with each row's latest span, best row wins: a row's growing union would chain rows on skewed scans
        # ponytail: O(n^2) over a page's spans; fine for <= a few hundred
        best = max(rows, key=lambda r: ratio(r[-1], sp), default=None)
        if best is not None and ratio(best[-1], sp) > 0.5:
            best.append(sp)
        else:
            rows.append([sp])
    rows.sort(key=lambda r: min(s.bbox[1] for s in r))
    lines = []
    for n, row in enumerate(rows, 1):
        row.sort(key=lambda s: s.bbox[0])
        text = row[0].text
        for a, b in zip(row, row[1:]):
            text += " " * max(1, int((b.bbox[0] - a.bbox[2]) // 8)) + b.text
        box = (min(s.bbox[0] for s in row), min(s.bbox[1] for s in row),
               max(s.bbox[2] for s in row), max(s.bbox[3] for s in row))
        lines.append(Line(id=f"p{page_no}l{n}", text=text, bbox=box, spans=row))
    return lines


def schema_c():
    from docintel.ai.schema import InvoiceExtraction

    class InvoiceExtractionC(InvoiceExtraction):  # same validation; only the schema sent to vLLM differs
        @classmethod
        def model_json_schema(cls, *a, **k):
            s = InvoiceExtraction.model_json_schema(*a, **k)
            for d in s["$defs"].values():
                ev = d["properties"].get("evidence")
                if ev:
                    ev["items"]["pattern"] = "^p[0-9]+l[0-9]+$"
            raw = s["$defs"]["NumField"]["properties"]["raw_text"]["anyOf"]
            next(b for b in raw if b.get("type") == "string")["pattern"] = "^[^0-9]*[0-9].*$"
            return s

    InvoiceExtractionC.__name__ = "InvoiceExtraction"
    return InvoiceExtractionC


POSTS: contextvars.ContextVar[list] = contextvars.ContextVar("posts")


def recorder():
    import httpx2

    class Recorder(httpx2.AsyncBaseTransport):
        """Keeps every raw response (LocalProvider retries invalid JSON once and hides the first attempt)."""

        def __init__(self):
            self.inner = httpx2.AsyncHTTPTransport()

        async def handle_async_request(self, request):
            t = time.monotonic()
            r = await self.inner.handle_async_request(request)
            body = await r.aread()
            rec = {"status": r.status_code, "s": round(time.monotonic() - t, 3)}
            try:
                d = json.loads(body)
                ch = d["choices"][0]
                rec |= {"finish_reason": ch["finish_reason"], "content": ch["message"]["content"], "usage": d.get("usage")}
            except Exception:
                rec["body"] = body[:2000].decode("utf-8", "replace")
            POSTS.get().append(rec)
            return httpx2.Response(r.status_code, content=body, headers={"content-type": "application/json"})

    return Recorder()


def load_docs():
    docs = [("synth", f"synth-{i}", None) for i in SYNTH]
    docs += [("cord", f"cord-{k}", None) for k in sorted(json.loads((PREP / "cord_truth.json").read_text()))]
    return docs


async def run(label: str, variant: str, conc: int) -> None:
    from docintel.ai.local import LocalProvider, estimate_tokens
    from docintel.ai.prompts import load_prompt
    from docintel.ai.schema import InvoiceExtraction
    from docintel.config import Settings
    from docintel.pipeline.ground import ground_field, ground_line_item
    from docintel.pipeline.layout import render_layout_text, wrap_document
    from docintel.types import PageText

    schema = schema_c() if variant == "C" else InvoiceExtraction
    system, version = load_prompt("extract")
    prov = LocalProvider(Settings(LLM_PROVIDER="local", LOCAL_LLM_BASE_URL=BASE_URL), transport=recorder())
    out = OUT / label
    out.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(conc)
    only = sys.argv[5:] or None  # optional doc ids (smoke test)

    async def one(dataset: str, doc: str) -> dict:
        prep = json.loads((PREP / f"{doc}.json").read_text())
        pages, lines, images = [], {}, []
        for p in prep["pages"]:
            ls = group_lines(p["spans"], p["page_no"])
            lines |= {ln.id: ln for ln in ls}
            pages.append(PageText(page_no=p["page_no"], width=p["width"], height=p["height"], source=p["source"], lines=ls))
            if p["image"]:
                images.append(Path(p["image"]).read_bytes())
        source = prep["pages"][0]["source"]
        text = wrap_document(render_layout_text(pages))
        rec = {"doc": doc, "dataset": dataset, "variant": variant, "conc": conc, "label": label, "prompt": version,
               "source": source, "n_pages": len(pages), "n_images": min(len(images), 4), "n_lines": len(lines),
               "estimate_tokens": estimate_tokens(system, text, images[:4]), "error": None, "result": None}
        async with sem:
            POSTS.set(posts := [])
            t = time.monotonic()
            try:
                res = await prov.complete(stage="extract", system=system, text=text, images=images, schema=schema)
                rec["result"] = res.parsed.model_dump(mode="json")
                rec["usage"] = {"in": res.input_tokens, "out": res.output_tokens}
            except Exception as e:  # noqa: BLE001 - every failure is a measurement
                rec["error"] = f"{type(e).__name__}: {e}"
            rec["latency_s"] = round(time.monotonic() - t, 3)
            rec["t_end"] = time.time()
        rec["posts"] = posts
        first = posts[0] if posts else {}
        try:
            InvoiceExtraction.model_validate_json(first.get("content") or "")
            ok = first.get("finish_reason") == "stop"
        except Exception as e:  # noqa: BLE001
            ok, rec["first_error"] = False, f"{first.get('finish_reason')}: {str(e)[:300]}"
        rec["first_valid"] = ok
        if rec["result"]:  # ground the final output on the cited lines
            parsed = schema.model_validate(rec["result"])
            rec["grounding"] = {f: {"status": g.status, "reason": (g.rejected or {}).get("reason")}
                                for f in HEADER for g in [ground_field(f, getattr(parsed.fields, f), lines, source)]}
            kept = [ground_line_item(it, lines)[0] is not None for it in parsed.line_items]
            rec["items_grounded"] = {"kept": sum(kept), "n": len(kept)}
        rec["line_ids"] = sorted(lines)
        (out / f"{doc}.json").write_text(json.dumps(rec, ensure_ascii=False))
        print(f"{doc:12} {variant} c{conc} {rec['latency_s']:6.1f}s first_valid={ok} posts={len(posts)} "
              f"fr={[p.get('finish_reason') for p in posts]} err={rec['error']}", flush=True)
        return rec

    docs = [(ds, d) for ds, d, _ in load_docs() if not only or d in only]
    t0 = time.monotonic()
    await asyncio.gather(*(one(ds, d) for ds, d in docs))
    wall = time.monotonic() - t0
    (out / "_run.json").write_text(json.dumps({"label": label, "variant": variant, "conc": conc, "n": len(docs),
                                               "wall_s": round(wall, 1), "calls_per_min": round(60 * len(docs) / wall, 2)}))
    print(f"wall {wall:.1f}s  {60 * len(docs) / wall:.2f} docs/min")


# ------------------------------------------------------------------ score (eval venv)
def _junk(obj: dict, line_ids: set[str]) -> list[str]:
    """Slot names holding junk: a string with no letter/digit, a money raw_text with no digit, an evidence item that
    is not a line ID of this document. `value` of money fields is a JSON number, so junk can only land in strings."""
    hits = []

    def bad_str(s) -> bool:
        return isinstance(s, str) and not any(c.isalnum() for c in s)

    for f, v in (obj.get("fields") or {}).items():
        if not isinstance(v, dict):
            continue
        sym = f == "currency" and isinstance(v.get("raw_text"), str) and re.search(r"[$€£₹¥￥]", v["raw_text"])
        if (bad_str(v.get("raw_text")) and not sym) or (f in MONEY_HDR and isinstance(v.get("raw_text"), str)
                                          and not re.search(r"\d", v["raw_text"])):
            hits.append(f"{f}.raw_text")
        if bad_str(v.get("value")):
            hits.append(f"{f}.value")
        if any(not (isinstance(e, str) and LINE_ID.match(e) and e in line_ids) for e in v.get("evidence") or []):
            hits.append(f"{f}.evidence")
    for it in obj.get("line_items") or []:
        if bad_str(it.get("description")):
            hits.append("line_items.description")
        if any(not (isinstance(e, str) and LINE_ID.match(e) and e in line_ids) for e in it.get("evidence") or []):
            hits.append("line_items.evidence")
    return hits


def _pct(xs, q):
    import numpy as np
    return float(np.percentile(xs, q)) if xs else float("nan")


def score() -> None:
    from collections import Counter

    from eval.metrics import classify, match_line_items, parse_money

    cord = json.loads((PREP / "cord_truth.json").read_text())
    summary, md = {}, []
    for run_dir in sorted(p for p in OUT.iterdir() if p.is_dir() and (p / "_run.json").exists()):
        meta = json.loads((run_dir / "_run.json").read_text())
        recs = [json.loads(p.read_text()) for p in sorted(run_dir.glob("[sc]*.json"))]
        for ds in ("synth", "cord"):
            rs = [r for r in recs if r["dataset"] == ds]
            if not rs:
                continue
            fields = HEADER if ds == "synth" else ["subtotal", "tax", "total"]
            acc = {f: 0 for f in fields}
            tp = npred = ntruth = count_ok = 0
            grounded = nonnull = kept = items = 0
            junk_final, junk_all = Counter(), Counter()
            k1000 = {"header": 0, "header_grounding": Counter(), "items_cells": 0, "items_cells_total": 0, "docs": []}
            for r in rs:
                truth = (json.loads((ROOT / "data/synth" / r["doc"][6:] / "truth.json").read_text()) if ds == "synth"
                         else cord[r["doc"][5:]]["truth"])
                res = r["result"] or {}
                for f in fields:
                    pred = ((res.get("fields") or {}).get(f) or {}).get("value")
                    acc[f] += classify(f, truth.get(f), pred) in ("correct", "correct_null")
                pi = [{k: it.get(k) for k in ("description", "quantity", "unit_price", "amount")}
                      for it in res.get("line_items") or []]
                m = match_line_items(truth["line_items"], pi)
                tp, npred, ntruth = tp + m["tp"], npred + m["n_pred"], ntruth + m["n_truth"]
                count_ok += len(pi) == len(truth["line_items"]) and bool(res)
                for f, g in (r.get("grounding") or {}).items():
                    if f in fields and g["status"] != "absent":
                        nonnull += 1
                        grounded += g["status"] in ("exact", "fuzzy", "inferred")
                kept += (r.get("items_grounded") or {}).get("kept", 0)
                items += (r.get("items_grounded") or {}).get("n", 0)
                # CORD prints '23.000' for 23000; a value exactly 1000x below truth means the model read the dot as decimal
                for f in [f for f in fields if f in MONEY_HDR]:
                    fv = (res.get("fields") or {}).get(f) or {}
                    pv, tv = parse_money(fv.get("value")) if fv.get("value") is not None else None, parse_money(truth.get(f)) if truth.get(f) is not None else None
                    if pv is not None and tv and pv * 1000 == tv:
                        k1000["header"] += 1
                        k1000["header_grounding"][r["grounding"][f]["status"]] += 1
                        k1000["docs"].append(f"{r['doc']}.{f} raw={fv.get('raw_text')!r} v={fv.get('value')}")
                tcells = {parse_money(it.get(c)) for it in truth["line_items"] for c in ("unit_price", "amount") if it.get(c)}
                for it in pi:
                    for c in ("unit_price", "amount"):
                        pv = parse_money(it.get(c)) if it.get(c) is not None else None
                        k1000["items_cells_total"] += pv is not None
                        if pv and pv * 1000 in tcells and pv not in tcells:
                            k1000["items_cells"] += 1
                ids = set(r["line_ids"])
                junk_final.update(_junk(res, ids))
                for p in r["posts"]:
                    try:
                        junk_all.update(_junk(json.loads(p.get("content") or ""), ids))
                    except (json.JSONDecodeError, TypeError, AttributeError):
                        pass
            n = len(rs)
            lp, lr = (tp / npred if npred else 0.0), (tp / ntruth if ntruth else 0.0)
            lf1 = 2 * lp * lr / (lp + lr) if lp + lr else 0.0
            per = {f: acc[f] / n for f in fields}
            lat = [r["latency_s"] for r in rs]
            row = {
                "label": run_dir.name, "variant": meta["variant"], "conc": meta["conc"], "n": n,
                "first_valid": sum(r["first_valid"] for r in rs), "final_ok": sum(r["error"] is None for r in rs),
                "errors": dict(Counter((r["error"] or "").split(":")[0] for r in rs if r["error"])),
                "first_finish": dict(Counter((r["posts"][0].get("finish_reason") if r["posts"] else "none") for r in rs)),
                "retries": sum(len(r["posts"]) > 1 for r in rs),
                "field_acc": per, "items_f1": lf1, "items_p": lp, "items_r": lr, "item_count_ok": count_ok / n,
                "mean_field_acc": (sum(per.values()) + lf1) / (len(per) + 1),
                "grounded_rate": grounded / nonnull if nonnull else None, "grounded_n": nonnull,
                "items_kept": kept / items if items else None,
                "k1000": k1000 | {"header_grounding": dict(k1000["header_grounding"])},
                "junk_final": dict(junk_final), "junk_all_posts": dict(junk_all),
                "lat_p50": _pct(lat, 50), "lat_p95": _pct(lat, 95), "lat_mean": statistics.mean(lat),
                "out_tokens_mean": statistics.mean([(r.get("usage") or {}).get("out", 0) for r in rs]),
                "in_tokens_mean": statistics.mean([(r.get("usage") or {}).get("in", 0) for r in rs]),
                "run_wall_s": meta["wall_s"], "run_calls_per_min": meta["calls_per_min"],
            }
            summary[f"{run_dir.name}/{ds}"] = row
            fa = " | ".join(f"{per[f]:.3f}" for f in fields)
            md.append(f"| {run_dir.name} | {ds} | {meta['variant']} | {meta['conc']} | {n} | "
                      f"{row['first_valid']}/{n} ({row['first_valid'] / n:.1%}) | {row['final_ok']}/{n} | {fa} | "
                      f"{lf1:.3f} | {row['item_count_ok']:.3f} | {row['mean_field_acc']:.3f} | "
                      f"{(row['grounded_rate'] or 0):.3f} (n={nonnull}) | {(row['items_kept'] or 0):.3f} | "
                      f"{dict(junk_final) or '-'} | {dict(junk_all) or '-'} | {row['lat_p50']:.1f} / {row['lat_p95']:.1f} |")
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    print("\n".join(md))


def cells() -> None:
    """(core venv) CORD line-item unit_price/amount cells exactly 1000x below a truth cell of the same document:
    how many, and whether ground_line_item kept or nulled them. score() only has per-item kept/n."""
    from decimal import Decimal

    from docintel.ai.schema import LineItem
    from docintel.pipeline.ground import ground_line_item
    from docintel.types import Line, Span

    cord = json.loads((PREP / "cord_truth.json").read_text())
    for run_dir in sorted(p for p in OUT.iterdir() if p.is_dir() and (p / "_run.json").exists()):
        hit, rejected, survived = ({"unit_price": 0, "amount": 0} for _ in range(3))
        for f in sorted(run_dir.glob("cord-*.json")):
            r = json.loads(f.read_text())
            prep = json.loads((PREP / f"{r['doc']}.json").read_text())
            lines = {ln.id: ln for p in prep["pages"] for ln in group_lines(p["spans"], p["page_no"])}
            truth = {Decimal(str(it[c])) for it in cord[r["doc"][5:]]["truth"]["line_items"]
                     for c in ("unit_price", "amount") if it.get(c)}
            for it in (r["result"] or {}).get("line_items") or []:
                item = LineItem.model_validate(it)
                kept, notes = ground_line_item(item, lines)
                for c in ("unit_price", "amount"):
                    v = getattr(item, c)
                    if v is not None and Decimal(str(v)) * 1000 in truth and Decimal(str(v)) not in truth:
                        hit[c] += 1
                        rejected[c] += any(n.startswith(f"{c}:ungrounded") for n in notes)
                        survived[c] += kept is not None and getattr(kept, c) is not None  # wrong cell reaches output
        print(f"{run_dir.name}: CORD item cells 1000x below truth {hit}; nulled by grounding {rejected}; still in output {survived}")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "run":
        asyncio.run(run(sys.argv[2], sys.argv[3], int(sys.argv[4])))
    else:
        {"prep-cord": prep_cord, "prep-ocr": prep_ocr, "prep-text": prep_text, "score": score, "cells": cells}[cmd]()
