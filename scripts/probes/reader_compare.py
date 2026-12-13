"""Task 8b / ruling R20 probe: RapidOCR (services/ocr engine, CPU) vs PaddleOCR-VL-1.8 `Spotting:` on plain vLLM.

Throwaway measurement script; kept because it documents how the numbers in task-8b-report.md were made.

  # 1. dump CORD test truth (needs `datasets`, so the eval venv)
  env -u PYTHONPATH eval/.venv/bin/python scripts/probes/reader_compare.py prep-cord
  # 2. run both readers (needs rapidocr, so the ocr venv; reader server on 127.0.0.1:8118)
  env -u PYTHONPATH PYTHONPATH=services/ocr/src services/ocr/.venv/bin/python scripts/probes/reader_compare.py run

Metric per document: share of truth values found in the reader's full text. Text values: casefold + collapsed
whitespace, substring. Amounts: digit string (separators removed) matched as a whole number in the text with
separators between digits removed (two variants: spaces kept / spaces removed, either counts).
"""
import base64
import io
import json
import re
import statistics
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = Path("/tmp/t8b")
OUT = ROOT / "eval/results/probes"
URL = "http://127.0.0.1:8118/v1/chat/completions"
N = 30
DATE_FMT = {"en_US": "%m/%d/%Y", "en_GB": "%d/%m/%Y", "de_DE": "%d.%m.%Y", "fr_FR": "%d/%m/%Y"}  # eval/synth/generate.py LOCALE_FMT
MAX_PIXELS = 2048 * 28 * 28  # card: spotting cap


def prep_cord() -> None:
    from datasets import load_dataset

    ds = load_dataset("naver-clova-ix/cord-v2", split="test", cache_dir=str(ROOT / "data/hf"))
    TMP.mkdir(exist_ok=True)
    gts = [json.loads(ds[i]["ground_truth"])["gt_parse"] for i in range(N)]
    (TMP / "cord_gt.json").write_text(json.dumps(gts))


# ---------- truth ----------
def _vals(v):
    return [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and x.strip()]


def cord_truth(g: dict) -> list[tuple[str, str]]:
    out = []

    def menu(m):
        for it in [m] if isinstance(m, dict) else (m or []):
            out.extend(("text", x) for x in _vals(it.get("nm")))
            out.extend(("amount", x) for x in _vals(it.get("price")))
            if it.get("sub"):
                menu(it["sub"])

    menu(g.get("menu"))
    st, tot = g.get("sub_total") or {}, g.get("total") or {}
    for v in (st.get("subtotal_price"), st.get("tax_price"), tot.get("total_price")):
        out.extend(("amount", x) for x in _vals(v))
    return out


def synth_truth(t: dict) -> list[tuple[str, str]]:
    out = [("text", t["invoice_number"]), ("text", date.fromisoformat(t["invoice_date"]).strftime(DATE_FMT[t["locale"]]))]
    out += [("text", t[k]) for k in ("supplier_name", "customer_name") if t.get(k)]
    out += [("amount", t[k]) for k in ("subtotal", "tax", "total") if t.get(k)]
    for li in t["line_items"]:
        out += [("text", li["description"])] if li.get("description") else []
        out += [("amount", li["amount"])] if li.get("amount") else []
    return out


# ---------- matching ----------
def norm_text(s: str) -> str:
    return " ".join(s.casefold().split())


def amount_variants(text: str) -> list[str]:
    a = re.sub(r"(?<=\d)[.,'  ](?=\d)", "", text)
    b = re.sub(r"(?<=\d) (?=\d)", "", a)
    return [a, b]


def found(kind: str, val: str, ntext: str, variants: list[str]) -> bool:
    if kind == "text":
        return norm_text(val) in ntext
    digits = re.sub(r"\D", "", val)
    if not digits:
        return False
    pat = re.compile(rf"(?<!\d){digits}(?!\d)")
    return any(pat.search(v) for v in variants)


def recall(truth, text: str) -> tuple[float, list]:
    nt, var = norm_text(text), amount_variants(text)
    miss = [v for k, v in truth if not found(k, v, nt, var)]
    return 1 - len(miss) / len(truth), miss


# ---------- readers ----------
LOC = re.compile(r"<\|LOC_(\d+)\|>")


def parse_spotting(content: str, w: int, h: int) -> list[tuple[str, list[tuple[float, float]]]]:
    """Lines with 8 LOC tokens -> (text, 4 points in ORIGINAL image pixels). The grid is 0-1000 relative to the
    image the model saw; upscaling is uniform, so dividing by 1000 and multiplying by the original size undoes it."""
    out = []
    for m in re.finditer(r"((?:(?!<\|LOC_).)*?)((?:<\|LOC_\d+\|>){8})", content, flags=re.S):
        n = [int(x) for x in LOC.findall(m.group(2))]
        out.append((m.group(1).strip(), [(n[i] / 1000 * w, n[i + 1] / 1000 * h) for i in range(0, 8, 2)]))
    return out


def spotting(img):
    import httpx
    from PIL import Image

    w, h = img.size
    scale = 2 if (w < 1500 and h < 1500) else 1  # card rule: both sides under 1500 -> x2 (LANCZOS)
    sent = img.resize((w * 2, h * 2), Image.Resampling.LANCZOS) if scale == 2 else img
    buf = io.BytesIO()
    sent.convert("RGB").save(buf, "PNG")
    req = {"model": "PaddleOCR-VL-1.8-0.9B", "temperature": 0,  # max_pixels=MAX_PIXELS is set server-side (--mm-processor-kwargs)
           "messages": [{"role": "user", "content": [
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}},
               {"type": "text", "text": "Spotting:"}]}]}
    t = time.perf_counter()
    r = httpx.post(URL, json=req, timeout=600).raise_for_status().json()
    dt = time.perf_counter() - t
    c = r["choices"][0]
    content = c["message"]["content"] or ""
    lines = parse_spotting(content, w, h)
    text = LOC.sub("", content)  # full text: every line, located or not
    return dict(text=text, lines=lines, latency=dt, finish=c["finish_reason"], usage=r["usage"], scale=scale, raw=content)


def rapid(engine, img):
    t = time.perf_counter()
    spans, _ = engine.read(img)
    dt = time.perf_counter() - t
    return dict(text="\n".join(s.text for s in spans), boxes=[s.bbox for s in spans], latency=dt)


def pick_synth() -> list[Path]:
    """Single-page dev docs, round-robin over dev templates so each template appears 2-3 times."""
    by_tpl: dict[str, list[Path]] = {}
    for d in sorted((ROOT / "data/synth").iterdir()):
        p = d / "truth.json"
        if p.exists() and (d / "scan.png").exists():
            t = json.loads(p.read_text())
            if t["split"] == "dev" and t["pages"] == 1:
                by_tpl.setdefault(t["template"], []).append(d)
    picked, i = [], 0
    while len(picked) < N:
        for tpl in sorted(by_tpl):
            if i < len(by_tpl[tpl]) and len(picked) < N:
                picked.append(by_tpl[tpl][i])
        i += 1
    return picked


def overlay(img, rap_boxes, spot_lines, path: Path) -> None:
    from PIL import ImageDraw

    im = img.convert("RGB").copy()
    d = ImageDraw.Draw(im)
    for x0, y0, x1, y1 in rap_boxes:
        d.rectangle((x0, y0, x1, y1), outline=(0, 90, 255), width=2)  # blue: RapidOCR
    for _, pts in spot_lines:
        d.polygon(pts, outline=(230, 0, 0), width=2)  # red: Spotting
    im.save(path)


def run() -> None:
    from PIL import Image

    from ocr_svc.engines import RapidOcrEngine

    eng = RapidOcrEngine()
    eng.read(Image.new("RGB", (200, 60), "white"))  # warm-up: model load not counted
    cord = json.loads((TMP / "cord_gt.json").read_text())
    jobs = [("synth", d.name, d / "scan.png", synth_truth(json.loads((d / "truth.json").read_text()))) for d in pick_synth()]
    jobs += [("cord", f"{i:04d}", ROOT / f"data/cord/test/{i:04d}.png", cord_truth(g)) for i, g in enumerate(cord)]
    ov_dir = OUT / "task-8b-overlays"
    ov_dir.mkdir(exist_ok=True)
    rows, ov_done = [], {"synth": 0, "cord": 0}
    for ds, sid, path, truth in jobs:
        img = Image.open(path).convert("RGB")
        r, s = rapid(eng, img), spotting(img)
        rr, rmiss = recall(truth, r["text"])
        sr, smiss = recall(truth, s["text"])
        rows.append(dict(ds=ds, id=sid, size=img.size, n_truth=len(truth), rapid_recall=rr, spot_recall=sr,
                         rapid_lat=r["latency"], spot_lat=s["latency"], spot_finish=s["finish"], spot_usage=s["usage"],
                         spot_scale=s["scale"], spot_lines=len(s["lines"]), rapid_lines=len(r["boxes"]),
                         rapid_miss=rmiss, spot_miss=smiss, spot_raw=s["raw"], rapid_text=r["text"]))
        print(f"{ds} {sid} n={len(truth)} rapid={rr:.2f} ({r['latency']:.2f}s) spot={sr:.2f} ({s['latency']:.2f}s, "
              f"{s['finish']}, {s['usage']['completion_tokens']} tok)", flush=True)
        if ov_done[ds] < 2:
            ov_done[ds] += 1
            overlay(img, r["boxes"], s["lines"], ov_dir / f"{ds}-{sid}.png")
    (OUT / "task-8b-reader-results.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    summarize(rows)


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def summarize(rows) -> None:
    for ds in ("synth", "cord"):
        rs = [r for r in rows if r["ds"] == ds]
        for k in ("rapid", "spot"):
            rec, lat = [r[f"{k}_recall"] for r in rs], [r[f"{k}_lat"] for r in rs]
            extra = f" length-stops={sum(r['spot_finish'] == 'length' for r in rs)}" if k == "spot" else ""
            print(f"{ds:5} {k:5} n={len(rs)} recall mean={statistics.mean(rec):.3f} median={statistics.median(rec):.3f} "
                  f"min={min(rec):.3f} lat p50={pct(lat, .5):.2f}s p95={pct(lat, .95):.2f}s{extra}")
        # secondary views (headline above is the specified metric)
        fb = [r["rapid_recall"] if r["spot_finish"] == "length" else r["spot_recall"] for r in rs]  # R20 fallback
        d = [r["spot_recall"] - r["rapid_recall"] for r in rs]
        print(f"{ds:5} spot+fallback-to-rapid-on-length mean={statistics.mean(fb):.3f} median={statistics.median(fb):.3f}")
        print(f"{ds:5} paired spot-rapid: wins={sum(x > 0 for x in d)} ties={sum(x == 0 for x in d)} "
              f"losses={sum(x < 0 for x in d)} mean diff={statistics.mean(d):+.3f}")
        for k, txt in (("rapid", lambda r: r["rapid_text"]), ("spot", lambda r: LOC.sub("", r["spot_raw"]))):
            # whitespace-insensitive text match: separates label spacing like "( L )" vs "(L)" from reading errors
            loose = [r[f"{k}_recall"] + sum(1 for v in r[f"{k}_miss"] if re.search(r"\D", re.sub(r"[\d.,\s-]", "", v) or "0")
                     and re.sub(r"\s", "", v.casefold()) in re.sub(r"\s", "", txt(r).casefold())) / r["n_truth"] for r in rs]
            print(f"{ds:5} {k:5} whitespace-insensitive text mean={statistics.mean(loose):.3f}")


if __name__ == "__main__":
    {"prep-cord": prep_cord, "run": run,
     "summary": lambda: summarize(json.loads((OUT / "task-8b-reader-results.json").read_text()))}[sys.argv[1]]()
