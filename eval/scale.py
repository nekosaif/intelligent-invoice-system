"""Scale test: one ~1000-page PDF made of fresh synthetic invoices (seed 4242), uploaded as a single file.

    python -m eval.scale --out data/synth_scale          # build the set (offline, deterministic)
    python -m eval.run --dataset scale                    # run it against the live system (up to 3 h)

data/synth_scale/NNNN/{clean.pdf,truth.json}, scale_1000.pdf (every clean.pdf in order) and scale_truth.json
(page ranges 1-based, cut points = first page of every invoice except the first). Scans are not rendered: the PDF is born-digital.
"""
import argparse
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlparse

from pypdf import PdfReader, PdfWriter

from eval.metrics import boundary_f1, classify

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]
SEED, TARGET = 4242, 1000


def build(out: Path, seed: int = SEED, target: int = TARGET) -> dict:
    from eval.synth.generate import generate
    out = Path(out)
    generate(out, n=1500, seed=seed, scans=False, stop_pages=target)  # ponytail: n=1500 only sizes the plan; stops at the crossing invoice
    w, segs, p = PdfWriter(), [], 1
    for d in sorted(out.glob("[0-9][0-9][0-9][0-9]")):
        r = PdfReader(d / "clean.pdf")
        for pg in r.pages:
            w.add_page(pg)
        segs.append({"invoice": d.name, "page_from": p, "page_to": p + len(r.pages) - 1})
        p += len(r.pages)
    w.write(out / "scale_1000.pdf")
    meta = {"seed": seed, "pages": p - 1, "invoices": len(segs), "truth_cuts": [s["page_from"] for s in segs if s["page_from"] != 1], "segments": segs}
    (out / "scale_truth.json").write_text(json.dumps(meta, indent=1))
    return meta


def _overlap(a: tuple, b: tuple) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)


def match(segs: list[dict], invs: list[dict]) -> dict:
    """Each extracted invoice goes to the truth segment its page range overlaps most; a segment keeps its best-overlapping
    invoice, the rest are extras (over-split). Invoices with no page range or no overlap are unplaced."""
    best: dict[str, tuple[int, dict]] = {}
    extra = unplaced = 0
    for inv in invs:
        if inv.get("page_from") is None:
            unplaced += 1
            continue
        rng = (inv["page_from"], inv.get("page_to") or inv["page_from"])
        ov = [(_overlap(rng, (s["page_from"], s["page_to"])), s["invoice"]) for s in segs]
        o, who = max(ov, key=lambda x: (x[0], -int(x[1])), default=(0, None))
        if o == 0:
            unplaced += 1
        elif who in best and best[who][0] >= o:
            extra += 1
        else:
            extra += who in best
            best[who] = (o, inv)
    return {"matched": {k: v[1] for k, v in best.items()}, "extra": extra, "unplaced": unplaced}


def score(segs: list[dict], truths: dict[str, dict], invs: list[dict], doc_cuts: list[int]) -> dict:
    """Field accuracy over ALL truth invoices (an invoice nobody extracted scores every field missed)."""
    m = match(segs, invs)
    per = {f: {"correct": 0, "correct_null": 0, "wrong": 0, "missed": 0, "hallucinated": 0} for f in FIELDS}
    all_ok = exact = 0
    for s in segs:
        inv = m["matched"].get(s["invoice"])
        pred = inv["fields"] if inv else {}
        oc = {f: classify(f, truths[s["invoice"]].get(f), pred.get(f)) for f in FIELDS}
        for f, o in oc.items():
            per[f][o] += 1
        all_ok += all(o in ("correct", "correct_null") for o in oc.values())
        exact += bool(inv) and (inv.get("page_from"), inv.get("page_to")) == (s["page_from"], s["page_to"])
    n = len(segs)
    good = sum(v["correct"] + v["correct_null"] for v in per.values())
    cuts = [s["page_from"] for s in segs if s["page_from"] != 1]
    return {"n_truth_invoices": n, "n_extracted": len(invs), "n_matched": len(m["matched"]), "n_extra": m["extra"], "n_unplaced": m["unplaced"],
            "field_accuracy": good / (n * len(FIELDS)) if n else None, "all_fields_correct": all_ok / n if n else None, "exact_page_range": exact / n if n else None,
            "per_field": per, "boundary": boundary_f1(cuts, doc_cuts)}


def sampler_host(base_url: str) -> str | None:
    """The host whose docker the sampler can read: only a stack on this machine. A remote stack (EVAL_BASE_URL elsewhere,
    e.g. the PRO 6000 run) gets None, and the report says memory was not measured on the run host."""
    h = urlparse(base_url).hostname
    return h if h in ("localhost", "127.0.0.1", "::1") else None


class MemSampler(threading.Thread):
    """Read-only `docker stats --no-stream` every few seconds; peak MiB of the run stack's own worker and OCR containers
    (compose project EVAL_COMPOSE_PROJECT, default docintel: docintel-worker-1, not docintel-dgx-worker-1 or other projects).
    Empty when docker is unavailable."""
    def __init__(self, every: float = 5.0, project: str | None = None):
        super().__init__(daemon=True)
        self.every, self.peak, self.stop_ev = every, {}, threading.Event()
        self.own = re.compile(rf"^{re.escape(project or os.environ.get('EVAL_COMPOSE_PROJECT', 'docintel'))}-(worker|ocr)-\d+$")

    def sample(self) -> bool:
        try:
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        for ln in out.splitlines():
            name, _, mem = ln.partition("\t")
            mib = _mib(mem.split("/")[0])
            if mib is not None and self.own.match(name):
                self.peak[name] = max(self.peak.get(name, 0.0), mib)
        return True

    def run(self):
        while not self.stop_ev.is_set() and self.sample():
            self.stop_ev.wait(self.every)

    def finish(self) -> dict:
        self.stop_ev.set()
        self.join(timeout=35)
        return {k: round(v, 1) for k, v in self.peak.items()}


def _mib(s: str) -> float | None:
    s = s.strip()
    for unit, k in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1048576)):
        if s.endswith(unit):
            try:
                return float(s[: -len(unit)]) * k
            except ValueError:
                return None
    return None


def evaluate_scale(api, root: Path, timeout_s: float | None = None) -> dict:
    """timeout_s: how long to wait for the file; default EVAL_SCALE_TIMEOUT_H hours (3). A slower model needs more (a harness limit, not a failure)."""
    timeout_s = timeout_s or float(os.environ.get("EVAL_SCALE_TIMEOUT_H", "3")) * 3600
    d = root / "synth_scale"
    meta = json.loads((d / "scale_truth.json").read_text())
    segs = meta["segments"]
    truths = {s["invoice"]: json.loads((d / s["invoice"] / "truth.json").read_text()) for s in segs}
    api.timeout_s = timeout_s
    host = sampler_host(os.environ.get("EVAL_BASE_URL", "https://localhost:8443"))
    mem = MemSampler() if host else None
    if mem:
        mem.start()
    try:
        res = api.process_file(d / "scale_1000.pdf")
    finally:
        peak = mem.finish() if mem else {}
    if res.get("duplicate_of"):
        raise SystemExit(f"scale file uploaded as a duplicate of file {res['duplicate_of']}: delete it and rerun")
    doc_cuts = sorted({x["page_from"] for x in res["documents"] if x.get("page_from") not in (None, 1)})
    fails: dict = {}
    if res.get("error_code"):
        fails[res["error_code"]] = fails.get(res["error_code"], 0) + 1
    for x in res["documents"]:
        if x.get("error_code"):
            fails[x["error_code"]] = fails.get(x["error_code"], 0) + 1
    sc = score(segs, truths, res["invoices"], doc_cuts)
    wall = res["wall_s"]
    return {"scale": {"pages": meta["pages"], "truth_invoices": meta["invoices"], "truth_cuts": len(meta["truth_cuts"]), "seed": meta["seed"], "file_status": res["status"], "error_code": res.get("error_code"),
                      "wall_s": wall, "server_s": res.get("server_s"), "pages_per_min": meta["pages"] / wall * 60 if wall else None, "n_documents": len(res["documents"]), "n_invoices": len(res["invoices"]),
                      "pred_cuts": doc_cuts, "failures_by_error_code": fails, "timeout_s": timeout_s, "peak_memory_mib": peak, "peak_memory_host": host, "stages": res.get("stages") or [], **sc},
            "invoice_ids": [s["invoice"] for s in segs]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/synth_scale")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--target-pages", type=int, default=TARGET)
    a = ap.parse_args()
    m = build(Path(a.out), a.seed, a.target_pages)
    print(m["pages"], "pages,", m["invoices"], "invoices,", len(m["truth_cuts"]), "cut points")
