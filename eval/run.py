"""Drive the running system and record everything needed to score and report it.

    python -m eval.run --dataset synth --split test --provider local --ablation none --limit 20 [--dry-run]

Datasets: synth, synth_scan, cord, sroie (per-document scoring), streams (boundary F1), register (reconciliation accuracy).
Writes eval/results/<run_id>.json. Owner rule R7: local models only; --provider claude needs EVAL_ALLOW_PAID=1.
Ablations are not per-request: restart the worker with the env flag (contracts section 5), then run with the matching --ablation.
run.py reads GET /config, stores it in the result file and refuses to run when it contradicts --ablation, --provider or --ocr.
Before uploading it aborts on any live file that may hold the same bytes (--fresh: on any live file at all). Every uploaded
file is deleted at the end of the run unless --keep-files; each document record keeps the evidence needed to diagnose it
(every invoice's field_meta, line-item meta, issues, the file's documents and stages, page engines).
--concurrency 1 gives unloaded per-document latency; at N > 1 latencies include queueing and the throughput is the figure.

Dry-run estimate (heuristic, no system needed): text tokens = characters / 4, where characters come from the PDF text layer,
or from the length of the ground-truth JSON when the input is an image; plus 1500 prompt + 700 schema tokens per read, plus
1600 per page image unless --ablation text_only; two reads unless --ablation no_second_reader. Output tokens = ground-truth
JSON characters / 3 + 200 per read. Cost = tokens x the --model price per million tokens (PRICES below, USD in/out; --price-in/--price-out override),
and exactly 0 for local. Spec section 17 expects roughly $0.08-0.12 per invoice on Opus 5.5 with a second read.
"""
import argparse
import csv
import hashlib
import json
import os
import shlex
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from eval.datasets import DATA, Sample, load
from eval.metrics import classify, match_line_items, normalize

RESULTS = Path(__file__).resolve().parent / "results"
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-fable-5-2": (8.0, 40.0)}  # USD per million tokens, input / output
PROMPT_TOK, SCHEMA_TOK, IMAGE_TOK, OUT_OVERHEAD = 1500, 700, 1600, 200


def _chars(s: Sample) -> int:
    if s.files and s.files[0].suffix == ".pdf":
        from pypdf import PdfReader
        return sum(len(p.extract_text() or "") for p in PdfReader(s.files[0]).pages)
    return len(json.dumps(s.truth))


def estimate(samples: list[Sample], provider: str, ablation: str, price_in: float, price_out: float) -> dict:
    reads = 1 if ablation == "no_second_reader" else 2
    tin = tout = pages = 0
    for s in samples:
        pages += s.pages
        tin += reads * (_chars(s) // 4 + PROMPT_TOK + SCHEMA_TOK + (0 if ablation == "text_only" else IMAGE_TOK * s.pages))
        tout += reads * ((len(json.dumps(s.truth)) if s.truth else _chars(s) // 2) // 3 + OUT_OVERHEAD)
    cost = 0.0 if provider == "local" else tin / 1e6 * price_in + tout / 1e6 * price_out
    return {"documents": len(samples), "pages": pages, "input_tokens": tin, "output_tokens": tout, "cost_usd": cost}


def _usage(runs: list[dict]) -> dict:
    u: dict = {}
    for r in runs:
        for k, v in (r.get("usage") or {}).items():
            if isinstance(v, (int, float)):
                u[k] = u.get(k, 0) + v
    return u


def evaluate(api, samples: list[Sample], provider: str, on_doc=None, concurrency: int = 1, reader: str | None = None) -> list[dict]:
    """Keeps `concurrency` samples in flight (upload, poll, collect); output order is sample order. wall_s is measured per
    sample from its own upload, so with concurrency > 1 it includes time queued behind the other in-flight files; the first
    `concurrency` samples start together on a possibly cold system and are all marked cold. reader (an explicit --ocr):
    stop as soon as a page reports another engine."""
    def one(i: int, s: Sample) -> dict:
        t0 = time.perf_counter()
        res = api.process(s)
        wall = res.get("wall_s", time.perf_counter() - t0)  # the client stops its clock at the terminal status (before the read-back GETs)
        for r in res["runs"]:
            if provider == "local" and str(r.get("provider") or "local").lower() != "local":
                raise SystemExit(f"sample {s.id}: the system used provider '{r.get("provider")}' during a --provider local run; stopping to avoid paid calls (owner rule R7)")
        eng = res.get("page_engines")
        if reader and eng and set(eng) - {reader}:
            raise SystemExit(f"sample {s.id}: pages were read by {eng}, not {reader}; refusing to label this run --ocr {reader} (C2)")
        dup = bool(res.get("duplicate_of"))  # cached result of an earlier upload: not a fresh run, never scored as one
        if dup:
            res = {**res, "status": "duplicate", "error_code": "duplicate_of", "invoices": [], "runs": []}  # its runs belong to the earlier file
        inv = res["invoices"][0] if res["invoices"] else None  # failed documents score as "no prediction": they stay in every denominator
        pred, meta = (inv["fields"], inv["meta"]) if inv else ({}, {})
        fields = {}
        for f in s.scored_fields:
            if f == "line_items":
                continue
            fields[f] = {"truth": s.truth.get(f), "pred": pred.get(f), "outcome": classify(f, s.truth.get(f), pred.get(f)),
                         "confidence": (meta.get(f) or {}).get("confidence"), "signals": (meta.get(f) or {}).get("signals") or {}}
        usage = _usage(res["runs"])
        return {"id": s.id, "status": res["status"], "error_code": res["error_code"], "pages": s.pages, "wall_s": wall, "server_s": res.get("server_s"), "readback_s": res.get("readback_s"), "duplicate_of": res.get("duplicate_of"),
                "cold": i < max(1, concurrency), "n_invoices": len(res["invoices"]), "page_engines": eng,
                     "fields": fields, "line_items": match_line_items(s.truth.get("line_items") or [], inv["line_items"] if inv else []) if "line_items" in s.scored_fields else None,
                     "issues": inv.get("issues", []) if inv else [], "needs_review": inv.get("needs_review") if inv else None, "usage": usage, "cost_usd": usage.get("cost_usd", usage.get("cost")),
                     "runs": [{k: r.get(k) for k in ("provider", "model", "prompt_version", "schema_version")} for r in res["runs"]],
                     # evidence for diagnosis after cleanup: every invoice of the file with its whole field_meta, line-item meta and issues; boundaries and stages
                     "evidence": {"file_id": res.get("file_id"), "documents": res.get("documents") or [], "stages": res.get("stages") or [], "invoices": res["invoices"]}}

    docs = []
    ex = ThreadPoolExecutor(max(1, concurrency))
    try:
        for d in ex.map(one, range(len(samples)), samples):  # map yields in submission order
            docs.append(d)
            if on_doc:
                on_doc(docs)
    finally:
        ex.shutdown(wait=True, cancel_futures=True)  # an abort (e.g. R7 cloud provider) must not start the queued samples
    return docs


ABLATION_FLAGS = {"text_only": ("extract_send_images", "never"), "text_image": ("extract_send_images", "always"), "no_second_reader": ("second_reader", "off"), "no_grounding": ("grounding_mode", "off")}
BASELINE = {"provider": "local", "extract_send_images": "ocr_pages", "second_reader": "always", "grounding_mode": "on", "ocr_engine": "rapidocr"}  # the local defaults
DEFAULT_IMAGES = {"local": "ocr_pages", "claude": "always"}  # core config.py: EXTRACT_SEND_IMAGES is "always" unless LLM_PROVIDER=local (R19)
TEXT_LAYER = {"synth", "streams", "register"}  # born-digital PDFs: their pages are read from the text layer (187 of 188 in the dev snapshot)


def _baseline(provider: str) -> dict:
    return {**BASELINE, "extract_send_images": DEFAULT_IMAGES.get(provider, "always")}


def arm(cfg: dict | None) -> str:
    """The run's name from what the live config actually sets (I9), not from the flags it was started with: the settings that
    differ from the defaults (the image default depends on the provider)."""
    if not cfg:
        return "unverified"
    base = _baseline(str(cfg.get("provider")).lower())
    diff = [f"{k}={cfg.get(k)}" for k, v in base.items() if str(cfg.get(k)).lower() != v]
    return "+".join(diff) or "baseline"


def check_switch(cfg: dict, key: str, val: str, worker_started_at: str | None = None) -> bool:
    """eval/ablate.sh after a worker restart: /config must show the setting, and its settings row
    (worker_settings_updated_at) must have been published by THIS worker, not left over from the previous one (m12).
    Returns whether freshness was checked (False only when the worker's start time could not be read)."""
    got = str(cfg.get(key)).lower()
    if got != val:
        raise SystemExit(f"/config {key}={got}, expected {val}")
    u = cfg.get("worker_settings_updated_at")
    if not u:
        raise SystemExit("/config has no worker_settings_updated_at: this core build cannot show whether the settings belong to the running worker (needs core round CE1)")
    if not worker_started_at:
        return False
    if datetime.fromisoformat(str(u).strip()) < datetime.fromisoformat(worker_started_at.strip()):  # docker's nanosecond Z timestamps parse on 3.13
        raise SystemExit(f"/config is stale: worker_settings_updated_at {u} is before the worker started ({worker_started_at})")
    return True


def check_config(cfg: dict, ablation: str, provider: str, ocr: str, calibration: dict | None = None) -> None:
    """Refuse to run when the live system is not configured as requested (an ablation is a worker restart, not a request flag).
    A missing or empty key is a refusal, never a pass: an unreadable config cannot validate anything. calibration (the
    checkout's file): refused when the worker reports another calibration_fitted (I8: the image was not rebuilt)."""
    get = lambda k: str(cfg.get(k) if cfg.get(k) not in (None, "") else cfg.get(k.upper(), "")).strip().lower()
    bad = [f"/config has no {k}" for k in ("provider", "extract_send_images", "second_reader", "grounding_mode") if not get(k)]
    if not bad and ablation != "none" and ABLATION_FLAGS[ablation] == ("extract_send_images", DEFAULT_IMAGES.get(provider, "always")):
        bad.append(f"--ablation {ablation} is a no-op: EXTRACT_SEND_IMAGES={ABLATION_FLAGS[ablation][1]} is already the {provider} default; run it as --ablation none")
    if not bad:
        flags = {n: kv for n, kv in ABLATION_FLAGS.items() if kv != ("extract_send_images", DEFAULT_IMAGES.get(provider, "always"))}  # the provider default is the baseline, not an arm
        for name, (key, val) in flags.items():
            if (get(key) == val) != (name == ablation):
                bad.append(f"--ablation {ablation} but {key.upper()}={get(key)} (restart the worker with {key.upper()}={val})" if name == ablation else
                           f"--ablation {ablation} but {key.upper()}={val} is set on the system")
        if get("provider") != provider:
            bad.append(f"--provider {provider} but the system provider is {get('provider')}")
    if ocr != "auto" and get("ocr_engine") != ocr:
        bad.append(f"--ocr {ocr} but the system OCR engine is {get('ocr_engine') or 'unreported'}")
    live = cfg.get("calibration_fitted")
    if calibration is not None and live is not None and bool(live) != bool(calibration.get("fitted")):
        bad.append(f"the checkout's calibration.json has fitted={bool(calibration.get('fitted'))} but the worker reports calibration_fitted={live} (rebuild the core image and recreate the worker)")
    if bad:
        raise SystemExit("live config does not match the requested run:\n  " + "\n  ".join(bad))


def preflight(api, paths: list[Path], fresh: bool) -> None:
    """Before any upload. --fresh: the stack must hold no live file. Otherwise any live file that may hold the same bytes as
    one this run will upload aborts the run (it would come back as duplicate_of, scored INVALID, owned by someone else).
    The API exposes no sha256 or owner yet, so an equal size_bytes counts as a possible collision; sha256 is used when present."""
    live = list(api.files())
    if fresh and live:
        raise SystemExit(f"--fresh: the stack holds {len(live)} live files (ids: {', '.join(str(f['id']) for f in live[:20])}{' ...' if len(live) > 20 else ''}); delete them first")
    mine = {p: (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()) for p in paths}
    sizes, shas = {v[0] for v in mine.values()}, {v[1] for v in mine.values()}
    hit = [f for f in live if (f["sha256"] in shas if f.get("sha256") else f.get("size_bytes") in sizes)]
    if hit:
        raise SystemExit(f"{len(hit)} live files may hold the bytes of files this run uploads (same {'sha256' if all(f.get('sha256') for f in hit) else 'size'}): "
                         + ", ".join(f"{f['id']} ({f.get('original_name')}, {f.get('size_bytes')} B)" for f in hit[:20]) + ("; ..." if len(hit) > 20 else "") + ". Delete them, or use a fresh stack")


def _sfx(split: str) -> str:
    """Dataset file suffix: the held-out test sets are streams_test/ and register_test.*; dev is the legacy (dev+test mixed) iteration set."""
    if split not in ("dev", "test"):
        raise SystemExit(f"streams and register exist for --split dev or test only, not {split!r}")
    return "_test" if split == "test" else ""


def evaluate_streams(api, root: Path, split: str = "dev") -> dict:
    sd = root / "synth" / f"streams{_sfx(split)}"
    bounds = json.loads((sd / "boundaries.json").read_text())
    out = []
    for name, segs in bounds.items():
        res = api.process_file(sd / name)
        if res.get("duplicate_of"):
            raise SystemExit(f"stream {name} uploaded as a duplicate of file {res['duplicate_of']} (an earlier upload, maybe another user's): delete it and rerun")
        pred = sorted({d["page_from"] for d in res["documents"] if d.get("page_from") not in (None, 1)})
        out.append({"name": name, "status": res["status"], "error_code": res["error_code"], "truth_cuts": [s["page_from"] for s in segs if s["page_from"] != 1], "pred_cuts": pred, "invoices": [x["invoice"] for x in segs if "invoice" in x]})
    return {"streams": out, "invoice_ids": sorted({i for x in out for i in x["invoices"]})}


def _uploaded(api, path: Path, what: str) -> str:
    up = api.upload(path)
    if up.get("duplicate_of"):
        raise SystemExit(f"{what} uploaded as a duplicate of file {up['duplicate_of']} (an earlier upload, maybe another user's): delete it and rerun")
    return up["id"]


def _ok_id(f: dict, what: str) -> str:
    if f.get("status") not in ("completed", "completed_with_errors") or not f.get("id"):
        raise SystemExit(f"{what} upload did not complete (status {f.get('status')}, error_code {f.get('error_code')}); cannot reconcile")
    return f["id"]


def evaluate_register(api, root: Path, limit: int | None, split: str = "dev") -> dict:
    from pypdf import PdfWriter
    base, sfx = root / "synth", _sfx(split)
    included = sorted(base.glob("[0-9][0-9][0-9][0-9]/clean.pdf"))
    if split == "test":  # the held-out register covers test-split invoices only
        included = [p for p in included if json.loads((p.parent / "truth.json").read_text()).get("split") == "test"]
    included = included[:limit]
    ids = {p.parent.name for p in included}
    injected = [m for m in json.loads((base / f"register{sfx}_mismatches.json").read_text()) if m["sample"] is None or m["sample"] in ids]  # only mismatches whose invoice is in the right-hand file
    expect = {"total_changed": "mismatch", "row_removed": "missing_left", "row_added": "missing_right"}
    keep = {normalize("invoice_number", json.loads((p.parent / "truth.json").read_text())["invoice_number"]) for p in included}
    keep |= {normalize("invoice_number", m["invoice_number"]) for m in injected if m["kind"] == "row_added"}
    with tempfile.TemporaryDirectory() as t:
        w = PdfWriter()
        for p in included:
            w.append(str(p))
        right = Path(t) / "invoices.pdf"
        w.write(right)
        left = base / f"register{sfx}.xlsx"
        if limit is not None:  # filtered register: only included invoices' rows plus the injected register-only rows, so nothing outside the limit shows as missing_right
            lines = (base / f"register{sfx}.csv").read_text().splitlines(keepends=True)
            left = Path(t) / "register.csv"
            left.write_text("".join(lines[:1] + [ln for ln in lines[1:] if normalize("invoice_number", next(csv.reader([ln]))[0]) in keep]))
        lid = _ok_id(api.wait(_uploaded(api, left, "register")), "register")
        rid = _ok_id(api.wait(_uploaded(api, right, "invoice PDF")), "invoice PDF")
    items = api.reconcile(lid, rid)
    got = {n: i["outcome"] for i in items if (n := normalize("invoice_number", i["invoice_number"])) in keep}  # belt and braces: items outside the included set never count
    inj = {normalize("invoice_number", m["invoice_number"]): expect[m["kind"]] for m in injected}
    rows = [{"invoice_number": m["invoice_number"], "kind": m["kind"], "expected": expect[m["kind"]], "got": got.get(normalize("invoice_number", m["invoice_number"]))} for m in injected]
    clean = {k: v for k, v in got.items() if k not in inj}
    return {"items": rows, "n_clean": len(clean), "false_alarms": sum(v != "match" for v in clean.values()), "invoice_ids": sorted(ids), "n_injected": len(injected),
            "reconciliation_items": items}  # every raw item (both numbers, outcome, diffs, notes): the run stays diagnosable after cleanup


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m eval.run")
    ap.add_argument("--dataset", required=True, choices=["synth", "synth_scan", "cord", "sroie", "streams", "register", "scale"])
    ap.add_argument("--split", default="test")
    ap.add_argument("--provider", choices=["local", "claude"], default="local")
    ap.add_argument("--ocr", choices=["auto", "rapidocr", "paddleocr_vl"], default="auto")
    ap.add_argument("--ablation", choices=["none", "text_only", "text_image", "no_second_reader", "no_grounding"], default="none")
    ap.add_argument("--label", default="", help="run label appended to the run id and stored in the result (e.g. the ablation script name)")
    ap.add_argument("--run-info", action="append", default=[], metavar="KEY=VALUE", help="run facts the stack cannot report (e.g. host=..., llm_rpm=...); stored as run_info in the result, repeatable")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=6, help="samples in flight at once; recorded in the result. Use 1 for unloaded per-document latency (no queueing)")
    ap.add_argument("--keep-files", action="store_true", help="do not delete the uploaded files at the end (for diagnosis in the database); the ids are recorded")
    ap.add_argument("--fresh", action="store_true", help="refuse to start unless the stack holds no live file at all")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-config-check", action="store_true", help="plumbing checks only (Task 26b-prep): do not require GET /config; refused with any ablation, and the result is marked config_checked=false")
    ap.add_argument("--data-dir", type=Path, default=DATA)
    ap.add_argument("--out-dir", type=Path, default=RESULTS)
    ap.add_argument("--model", choices=list(PRICES), default="claude-opus-5-5", help="sets the dry-run price table")
    ap.add_argument("--price-in", type=float, help="USD per million input tokens (default: from --model)")
    ap.add_argument("--price-out", type=float, help="USD per million output tokens (default: from --model)")
    a = ap.parse_args(argv)
    if bad := [kv for kv in a.run_info if "=" not in kv]:
        raise SystemExit(f"--run-info needs KEY=VALUE, got {bad}")
    if a.provider != "local" and not a.dry_run and os.environ.get("EVAL_ALLOW_PAID") != "1":
        raise SystemExit("--provider claude spends money: get owner approval, review the --dry-run estimate, then set EVAL_ALLOW_PAID=1")

    if a.dataset == "streams":
        from pypdf import PdfReader
        samples = [Sample(id=p.name, files=[p], truth={}, scored_fields=[], split="stream", pages=len(PdfReader(p).pages)) for p in sorted((a.data_dir / "synth" / f"streams{_sfx(a.split)}").glob("*.pdf"))[: a.limit]]
    elif a.dataset == "register":
        samples = []
    elif a.dataset == "scale":  # one ~1000-page file (python -m eval.scale builds it); not a split
        from pypdf import PdfReader
        a.split = "scale"
        f = a.data_dir / "synth_scale" / "scale_1000.pdf"
        samples = [Sample(id=f.name, files=[f], truth={}, scored_fields=[], split="scale", pages=len(PdfReader(f).pages))]
    else:
        samples = load(a.dataset, a.split, a.limit, a.data_dir)
    if a.dry_run:
        for k, v in estimate(samples, a.provider, a.ablation, a.price_in or PRICES[a.model][0], a.price_out or PRICES[a.model][1]).items():
            print(f"{k}: {v:.2f}" if k == "cost_usd" else f"{k}: {v}")
        return
    if a.ablation == "text_only" and a.dataset in TEXT_LAYER:
        raise SystemExit(f"--ablation text_only on {a.dataset} is a no-op: its PDFs are born-digital (text-layer pages), and the local baseline (EXTRACT_SEND_IMAGES=ocr_pages) "
                         "already sends no image for a text-layer page. Compare the text_image arm (EXTRACT_SEND_IMAGES=always) against the baseline instead (I9)")
    from eval.client import Api
    api = Api()
    api.login()
    if a.skip_config_check:
        if a.ablation != "none":
            raise SystemExit("--skip-config-check cannot be combined with an ablation")
        cfg = None
    else:
        try:
            cfg = api.config()
        except Exception as e:  # admin login and EVAL_MODE are needed; without /config the run cannot be validated
            raise SystemExit(f"cannot read GET /api/v1/config ({e}); log in as admin") from e
        check_config(cfg, a.ablation, a.provider, a.ocr, _calibration())
    # merged scans carry PIL's creation time, so fresh bytes every run; the register run's built files (filtered CSV, merged
    # PDF) cannot be checked before they exist: evaluate_register and evaluate_streams abort on duplicate_of instead
    paths = [s.files[0] for s in samples if len(s.files) == 1] or [p for p in [a.data_dir / "synth" / f"register{_sfx(a.split) if a.dataset == 'register' else ''}.xlsx"] if a.dataset == "register" and a.limit is None]
    preflight(api, [p for p in paths if p.is_file()], a.fresh)
    the_arm = arm(cfg)
    run_id = f"{a.dataset}-{a.split}-{a.provider}-{the_arm.replace('=', '-').replace('+', '_')}{'-' + a.label if a.label else ''}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
    result = {"run_id": run_id, "dataset": a.dataset, "split": a.split, "provider": a.provider, "ocr": a.ocr, "ablation": a.ablation, "arm": the_arm, "label": a.label, "run_info": dict(kv.split("=", 1) for kv in a.run_info), "limit": a.limit, "concurrency": a.concurrency,
              "command": "python -m eval.run " + shlex.join(argv if argv is not None else sys.argv[1:]), "started_at": datetime.now(timezone.utc).isoformat(),
              "config": cfg, "config_checked": cfg is not None, "system": api.system_info(), "calibration": _calibration(), "complete": False}
    a.out_dir.mkdir(parents=True, exist_ok=True)
    out = a.out_dir / f"{run_id}.json"

    def save(docs=None):
        if docs is not None:
            result["documents"] = docs
        out.write_text(json.dumps(result, indent=1, default=str))

    try:
        if a.dataset == "streams":
            result |= {"kind": "streams", **evaluate_streams(api, a.data_dir, a.split)}
        elif a.dataset == "scale":
            from eval.scale import evaluate_scale
            result |= {"kind": "scale", **evaluate_scale(api, a.data_dir)}
        elif a.dataset == "register":
            result |= {"kind": "register", **evaluate_register(api, a.data_dir, a.limit, a.split)}
        else:
            result["kind"] = "documents"
            result["documents"] = evaluate(api, samples, a.provider, on_doc=save, concurrency=a.concurrency, reader=None if a.ocr == "auto" else a.ocr)  # partial results are on disk after every document
        result["complete"] = True
    finally:
        result["finished_at"] = datetime.now(timezone.utc).isoformat()  # before cleanup: throughput covers processing only
        if a.keep_files:
            result["kept_file_ids"] = list(api.uploaded)
        else:
            result["cleanup_failed_file_ids"] = api.cleanup()
        save()
    print(out)


def _calibration() -> dict | None:
    p = Path(__file__).resolve().parents[1] / "services/core/src/docintel/pipeline/calibration.json"
    return json.loads(p.read_text()) if p.is_file() else None


if __name__ == "__main__":
    main()
