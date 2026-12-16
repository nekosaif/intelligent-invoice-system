"""Render docs/evaluation/REPORT.md from eval/results/*.json and nothing else.

    python -m eval.report [--results eval/results] [--out docs/evaluation/REPORT.md]

Every figure is computed here from the per-document records in the result files; synthetic and real datasets get separate
sections and are never pooled. Every table carries its denominator.
"""
import argparse
import json
import shlex
from datetime import datetime
from pathlib import Path

from eval.metrics import boundary_f1, bootstrap_ci, summarize
from eval.run import TEXT_LAYER, arm as _arm

ROOT = Path(__file__).resolve().parents[1]
REAL = {"cord", "sroie"}


def f3(x):
    return "n/a" if x is None else f"{x:.3f}"


def _n0(x):
    return "n/a" if x is None else f"{x:.0f}"


def ci(x, lo_hi):
    return f3(x) + ("" if not lo_hi or lo_hi[0] != lo_hi[0] else f" [{lo_hi[0]:.3f}, {lo_hi[1]:.3f}]")


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]) + "\n"


def _host(r) -> str:
    """The hardware class the model ran on, never a machine: NVIDIA RTX 4090, NVIDIA RTX PRO 6000 Blackwell or NVIDIA DGX Spark (GB10).
    The published runs carry no run_info, so their class comes from the run label; every run with run_info.host ran on DGX Spark."""
    if (r.get("run_info") or {}).get("host"):
        return "DGX Spark (GB10)"
    lab = r.get("label") or ""
    named = "NVIDIA RTX PRO 6000 Blackwell" if "pro6000" in lab else "NVIDIA RTX 4090" if "4090" in lab else None
    return f"{named} (from the run label; the file does not record the host)" if named else "not recorded in the result file (see HARDWARE.md)"


def _model(r) -> str:
    return ((r.get("config") or {}).get("models") or {}).get("extract") or (r.get("run_info") or {}).get("model") or "not recorded"


def _conc(r) -> str:
    """Harness documents in flight / worker LLM_CONCURRENCY, then the worker's LLM_RPM throttle."""
    rpm = (r.get("run_info") or {}).get("llm_rpm") or "not recorded (default 50)"
    return f"{r.get('concurrency', 1)} / {(r.get('config') or {}).get('llm_concurrency', 'n/a')}, LLM_RPM {rpm}"


def _where(r) -> str:
    c = r.get("config") or {}
    dgx = " (LLM inference only; document pipeline on the x86 host's CPU)" if (r.get("run_info") or {}).get("host") else ""
    return f" Model {_model(r)}, hardware: {_host(r)}{dgx}; build_id {c.get('build_id') or 'not recorded'}; harness / LLM concurrency {_conc(r)}."


def _command(r) -> str:
    """The recorded command without --run-info values or absolute paths: they name private hosts and directories (the Hardware column gives the hardware class)."""
    cmd = r.get("command")
    if not cmd:
        return "(command not recorded)"
    toks, out, skip = shlex.split(cmd), [], False
    for t in toks:
        if skip or t == "--run-info":
            skip = not skip
            continue
        out.append("<path>" if t.startswith(("/", "~", "<")) else t)
    return cmd if out == toks else shlex.join(out) + "  # --run-info values and local paths left out"


def _label(r):
    """What the run actually was, from the live config it recorded (I9), then the flags it was started with."""
    c = r.get("config") or {}
    arm = r.get("arm") or (_arm(c) + " (derived from the recorded config)" if c else "not recorded")
    live = ", ".join(f"{k} {c[k]}" for k in ("extract_send_images", "second_reader", "grounding_mode") if k in c) or "live config not recorded"
    note = ""
    if r.get("dataset") in TEXT_LAYER and c.get("extract_send_images") in ("ocr_pages", "never"):
        note = f" {r['dataset']} PDFs are born-digital (text-layer pages), so with extract_send_images={c['extract_send_images']} text-layer pages send no image: on them this arm is text only."
    return (f"{r['dataset']} {r.get('split', '')}, arm {arm} ({live}; reader {_reader(r)}), provider {r.get('provider')}, "
            f"flags --ocr {r.get('ocr')} --ablation {r.get('ablation')}{' --label ' + r['label'] if r.get('label') else ''}, concurrency {r.get('concurrency', 1)}.{note}{_where(r)}")


def _reader(r) -> str:
    """The reader named only when the pages show it (C2): /config's ocr_engine is an echo of the worker env."""
    cfg = (r.get("config") or {}).get("ocr_engine") or "unreported"
    eng = [d.get("page_engines") for d in r.get("documents", [])]
    seen: dict = {}
    for e in eng:
        for k, v in (e or {}).items():
            seen[k] = seen.get(k, 0) + v
    if not any(e is not None for e in eng):
        return f"{cfg} per /config, not verified per page (the API reports no page engine)"
    if set(seen) - {cfg}:
        return f"**READER MISMATCH: /config says {cfg}, pages were read by " + ", ".join(f"{k} {v}" for k, v in sorted(seen.items())) + "**"
    return f"{cfg} (verified on {sum(seen.values())} OCR pages)" if seen else f"{cfg} (no OCR page in this run)"


def _throughput(r, n):
    """Documents per minute over the run's own clock (started_at to finished_at); meaningless without the concurrency."""
    try:
        m = (datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["started_at"])).total_seconds() / 60
        return n / m if m > 0 else None
    except (KeyError, TypeError, ValueError):
        return None


def _calibration_note(c):
    if not c:
        return "no calibration.json was found when this run started (confidence coefficients not recorded)"
    kind = "fitted on the synthetic development split" if c.get("fitted") else "hand-set (not fitted)"
    return f"{kind}: " + ", ".join(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}" for k, v in c.items() if k != "fitted")


def _calibration_live(r) -> str:
    live = (r.get("config") or {}).get("calibration_fitted")
    return "calibration_fitted not reported by /config" if live is None else f"calibration_fitted={live} (live /config)"


def _calibration_mismatch(r) -> str:
    """The coefficients come from the checkout's file; the live worker reports its own state in /config (I8)."""
    live = (r.get("config") or {}).get("calibration_fitted")
    mine = bool((r.get("calibration") or {}).get("fitted"))
    return "" if live is None or bool(live) == mine else f" **MISMATCH: the live system reported calibration_fitted={live}, so these are not the coefficients it used.**"


def _run_section(r) -> str:
    docs = r.get("documents", [])
    s = summarize(docs)
    h, li, t, c, cost = s["hallucination"], s["line_items"], s["time_s"], s["calibration"], s["cost"]
    inval = f"**INVALID RUN: {s['n_duplicates']} of {s['n_documents']} documents were duplicates of earlier uploads (cached results, counted as failures, not timed). Delete the earlier files and rerun.** " if s["n_duplicates"] else ""
    if s["n_in_run_duplicates"]:
        inval += (f"{s['n_in_run_duplicates']} byte-identical copies in the dataset ({', '.join(f'{a}/{b}' for a, b in s['in_run_duplicate_pairs'])}): the system returned each copy as duplicate_of the original's upload "
                  "in this same run, so each copy is scored with the original's prediction against its own truth and is left out of the timings. ")
    out = [f"#### {r['run_id']}\n", inval + f"{_label(r)} " + ("" if r.get("complete") else "**INCOMPLETE RUN: stopped before every sample was processed.** ") + f"Confidence: {_calibration_live(r)}. Denominator: {s['n_documents']} documents.\n",
           "```\n" + _command(r) + "\n```\n"]
    n = s["n_documents"]
    k = r.get("concurrency", 1)
    lat = "unloaded (concurrency 1)" if k == 1 else f"includes queueing behind {k} in flight"
    old = li["scorer"] == "legacy"
    legacy = ": **LEGACY line-item score, rows matched on description and amount only; quantity and unit price were not checked**" if old else ": a row counts only when every scored cell is right"
    out.append(table(["Measure", "Value", "Denominator"], [
        ["Document success rate (95% CI)", ci(s["document_success_rate"], s["document_success_ci"]), f"n={n} documents ({s['n_failed']} failed, kept in)"],
        ["All fields correct (95% CI)" + (", LEGACY (its line-item part is the legacy row match)" if old else ""), ci(s["all_fields_correct"], s["all_fields_correct_ci"]), f"n={n} documents"],
        ["Hallucination rate", f3(h["rate"]), f"{h['count']} of {h['null_truth_fields']} fields whose truth is null; {h['docs_with_any']} of {h['n_documents']} documents had one"],
        ["Sent to review (needs_review)", f3(s["review"]["rate"]), f"{s['review']['n_needs_review']} of {s['review']['n_with_invoice']} documents that produced an invoice (first invoice per document)"],
        ["Line items P / R / F1 (F1 95% CI)" + legacy, f"{f3(li['precision'])} / {f3(li['recall'])} / {ci(li['f1'], li['f1_ci'])}", f"n={li['n_documents']} documents, {li['n_truth_rows']} truth rows, {li['n_pred_rows']} predicted rows"],
        ["Calibration error (ECE, 10 bins)", f3(c["ece"]), f"n={c['n']} predicted fields with a confidence"],
        [f"Latency per document, warm p50 / p95 (s), {lat}", f"{f3(t['per_document_warm']['p50'])} / {f3(t['per_document_warm']['p95'])}", f"n={t['per_document_warm']['n']} warm documents"],
        [f"Latency per page, warm p50 / p95 (s), {lat}", f"{f3(t['per_page_warm']['p50'])} / {f3(t['per_page_warm']['p95'])}", f"n={t['per_page_warm']['n']} warm documents"],
        [f"Server latency per document, warm p50 / p95 (s) (file created_at to terminal status), {lat}", f"{f3(t['server_per_document_warm']['p50'])} / {f3(t['server_per_document_warm']['p95'])}", f"n={t['server_per_document_warm']['n']} warm documents"],
        [f"Throughput (documents per minute) at concurrency {k}", f3(_throughput(r, n - s["n_duplicates"] - s["n_in_run_duplicates"])), f"n={n - s['n_duplicates'] - s['n_in_run_duplicates']} processed documents (duplicates excluded), {k} in flight, run start to end"],
        [f"Cold documents (s): the first {k} started together", ", ".join(f"{x:.2f}" for x in t["cold_documents"]) or "n/a", f"n={len(t['cold_documents'])}"],
        ["Cost per document (USD) / mean tokens in, out", f"{f3(cost['mean_per_document_usd'])} / {_n0(cost['mean_input_tokens'])}, {_n0(cost['mean_output_tokens'])}", f"n={cost['n_documents_with_cost']} documents with usage"]]))
    out.append(f"Per field (n = documents scored for the field; failed documents count as missed):\n\n" + table(
        ["Field", "n", "Precision", "Recall", "F1 (95% CI)", "Hallucinated"], [[f, v["n"], f3(v["precision"]), f3(v["recall"]), ci(v["f1"], v["f1_ci"]), v["hallucinated"]] for f, v in s["fields"].items()]))
    if li["columns"]:
        out.append("Line-item cells (correct cells on description-aligned rows; precision over every predicted non-null cell, so a value predicted where the truth cell is empty counts against it; recall over non-null truth cells):\n\n" + table(
            ["Column", "Correct", "Precision", "Recall", "F1", "Denominator"], [[col, v["correct"], f3(v["precision"]), f3(v["recall"]), f3(v["f1"]), f"{v['n_pred']} predicted, {v['n_truth']} truth cells"] for col, v in li["columns"].items()]))
    if c["risk_coverage"]:
        rc = c["risk_coverage"]
        pts = [rc[min(len(rc) - 1, round(q * len(rc)) - 1)] for q in (0.25, 0.5, 0.75, 1.0)]
        out.append(f"Risk-coverage (n={c['n']} predicted fields; error rate among the most confident fraction kept):\n\n" + table(["Coverage", "Error rate"], [[f3(a), f3(b)] for a, b in pts]))
    if s["failures"]:
        out.append(f"Failures by error_code (denominator {n} documents):\n\n" + table(["error_code", "documents"], sorted(s["failures"].items())))
    return "\n".join(out)


WHO = ["Run", "Model", "Hardware", "build_id", "Harness / LLM concurrency, LLM_RPM"]


def _who(r) -> list:
    return [r["run_id"], _model(r), _host(r), (r.get("config") or {}).get("build_id") or "not recorded", _conc(r)]


def _series(r):
    """Row order: the published runs, then Qwen3.5-9B on DGX Spark, then other models on DGX Spark."""
    return (0 if not (r.get("run_info") or {}).get("host") else 1 if "9b" in _model(r).lower() else 2, r["run_id"])


def _subset(r) -> str:
    return " (transport retry of failed documents only: a subset, not a full run)" if (r.get("label") or "").endswith("-retry") else ""


def _comparison(group) -> str:
    rows = []
    for r in sorted(group, key=_series):
        s = summarize(r.get("documents", []))
        rows.append(_who(r) + [r.get("provider"), _reader(r), r.get("arm") or (_arm(r["config"]) if r.get("config") else f"not recorded (--ablation {r.get('ablation')})"), f"n={s['n_documents']}" + _subset(r) + (f" INVALID: {s['n_duplicates']} duplicates" if s["n_duplicates"] else "") + (f" ({s['n_in_run_duplicates']} dataset copies scored with the original's prediction)" if s["n_in_run_duplicates"] else ""), ci(s["document_success_rate"], s["document_success_ci"]), ci(s["all_fields_correct"], s["all_fields_correct_ci"]) + (" (legacy)" if s["line_items"]["scorer"] == "legacy" else ""),
                     f"{f3(s['hallucination']['rate'])} ({s['hallucination']['count']}/{s['hallucination']['null_truth_fields']})", f3(s["line_items"]["f1"]) + (" (legacy)" if s["line_items"]["scorer"] == "legacy" else "")])
    return table(WHO + ["Provider", "Reader", "Arm (live config)", "Documents", "Success (95% CI)", "All fields correct (95% CI)", "Hallucination rate", "Line-item F1 (all cells; legacy: description and amount only)"], rows)


def _heldout(r) -> str:
    ids = r.get("invoice_ids") or []
    what = "held-out: built only from test-split invoices" if r.get("split") == "test" else "dev iteration set: mixes dev and test invoices, not for the published numbers"
    return f"Split `{r.get('split')}` ({what}); {len(ids)} invoice ids recorded in the result file."


STREAMS = ["Streams", "Cut points (truth)", "Precision", "Recall", "Boundary F1 (95% CI over streams)"]


def _streams_row(r) -> list:
    st = r.get("streams", [])
    agg = {k: sum(boundary_f1(x["truth_cuts"], x["pred_cuts"])[k] for x in st) for k in ("tp", "fp", "fn")}
    p, rc = agg["tp"] / max(agg["tp"] + agg["fp"], 1), agg["tp"] / max(agg["tp"] + agg["fn"], 1)
    return [f"n={len(st)}", agg["tp"] + agg["fn"], f3(p), f3(rc), ci(_f(st), bootstrap_ci(st, stat=_f))]


def _streams(r) -> str:
    return f"#### {r['run_id']}\n\n{_label(r)}\n\n{_heldout(r)}\n\n```\n{_command(r)}\n```\n\n" + table(STREAMS, [_streams_row(r)])


def _f(xs):
    a = {k: sum(boundary_f1(x["truth_cuts"], x["pred_cuts"])[k] for x in xs) for k in ("tp", "fp", "fn")}
    p, r = a["tp"] / max(a["tp"] + a["fp"], 1), a["tp"] / max(a["tp"] + a["fn"], 1)
    return 2 * p * r / (p + r) if p + r else 0.0


def _rerun(r) -> str:
    return ("**Re-run after a harness fix (pipeline unchanged).** The first run's client read invoice numbers from fields the reconciliation API does not return, so it scored "
            "every item as unknown; its file is under eval/results/superseded/. The re-run's build_id can differ from the other runs: the stack was rebuilt after the "
            "final runs with a post-freeze fix that does not touch extraction or reconciliation (see the summary). ") if r.get("label", "").endswith("harnessfix") else ""


def _register_kinds(r) -> list:
    items = r.get("items", [])
    return [[k, sum(x["kind"] == k for x in items), sum(x["got"] == x["expected"] for x in items if x["kind"] == k)] for k in sorted({x["kind"] for x in items})]


def _register_detected(r) -> str:
    ok = [x["got"] == x["expected"] for x in r.get("items", [])]
    return f"{sum(ok)} of {len(ok)} = {f3(sum(ok) / len(ok) if ok else None)} [{', '.join(f'{x:.3f}' for x in bootstrap_ci([float(o) for o in ok]))}]"


def _register(r) -> str:
    return (f"#### {r['run_id']}\n\n{_rerun(r)}{_label(r)}\n\n{_heldout(r)}\n\n```\n{_command(r)}\n```\n\nReconciliation accuracy on injected mismatches: {_register_detected(r)}. "
            f"False alarms: {r.get('false_alarms')} of {r.get('n_clean')} non-injected invoices.\n\n" + table(["Injected kind", "n", "Detected"], _register_kinds(r)))


def _scale(r) -> str:
    x = r.get("scale") or {}
    b = x.get("boundary") or {}
    # results without peak_memory_host sampled the eval machine's docker, whatever host served the run: never shown
    mem = (", ".join(f"{k} {v:.0f} MiB" for k, v in (x.get("peak_memory_mib") or {}).items()) or "not obtained (docker stats unavailable)") if x.get("peak_memory_host") \
        else "not measured on the run host (the stack was remote; the sampler can only read the eval machine's docker)"
    return (f"#### {r['run_id']}\n\n{_label(r)}\n\nScale test: one file of {x.get('pages')} pages holding {x.get('truth_invoices')} fresh synthetic invoices (seed {x.get('seed')}, not dev or test documents); `{_command(r)}`.\n\n"
            + table(["Measure", "Value", "Denominator"], [
                ["File status / error_code", f"{x.get('file_status')} / {x.get('error_code')}", "1 file"],
                ["Wall time (s) / pages per minute", f"{f3(x.get('wall_s'))} / {f3(x.get('pages_per_min'))}", f"{x.get('pages')} pages"],
                ["Documents / invoices produced", f"{x.get('n_documents')} / {x.get('n_invoices')}", f"{x.get('truth_invoices')} truth invoices ({x.get('n_matched')} matched by page range, {x.get('n_extra')} extra, {x.get('n_unplaced')} unplaced)"],
                ["Boundary P / R / F1", f"{f3(b.get('precision'))} / {f3(b.get('recall'))} / {f3(b.get('f1'))}", f"{x.get('truth_cuts')} cut points (no interval: one stream)"],
                ["Field accuracy (8 scalar fields, all truth invoices)", f3(x.get("field_accuracy")), f"{x.get('truth_invoices')} invoices x 8 fields; unextracted invoices count as missed"],
                ["All fields correct", f3(x.get("all_fields_correct")), f"{x.get('truth_invoices')} invoices"],
                ["Exact page range", f3(x.get("exact_page_range")), f"{x.get('truth_invoices')} invoices"],
                ["Failures by error_code", json.dumps(x.get("failures_by_error_code") or {}), "file and document level"],
                ["Peak memory (worker and OCR containers of the run's stack)", mem, "docker stats sampled every 5 s"]]))


def _side_by_side(sel) -> str:
    """Streams, register and scale have one row per run; put the runs next to each other before the per-run sections."""
    out = []
    for kind, title, head, row in (
            ("streams", "document splitting (held-out streams)", STREAMS, _streams_row),
            ("register", "register reconciliation", ["Detected on injected mismatches (95% CI over items)", "Per kind (detected of n)", "False alarms"],
             lambda r: [_register_detected(r), ", ".join(f"{k} {d}/{n}" for k, n, d in _register_kinds(r)), f"{r.get('false_alarms')} of {r.get('n_clean')} non-injected invoices"]),
            ("scale", "one 1000-page file", ["Status / error_code", "Wall s / pages per minute", "Invoices produced / truth", "Boundary F1", "Field accuracy", "All fields correct (headers only)", "Exact page range", "Failures by error_code"],
             lambda r: (lambda x: [f"{x.get('file_status')} / {x.get('error_code')}", f"{f3(x.get('wall_s'))} / {f3(x.get('pages_per_min'))}", f"{x.get('n_invoices')} / {x.get('truth_invoices')}",
                                   f3((x.get('boundary') or {}).get('f1')), f3(x.get('field_accuracy')), f3(x.get('all_fields_correct')), f3(x.get('exact_page_range')), json.dumps(x.get('failures_by_error_code') or {})])(r.get("scale") or {}))):
        g = sorted((r for r in sel if r.get("kind") == kind), key=_series)
        if g:
            out.append(f"### Side by side: {title}\n\nOne row per run, published runs first; the per-run sections below give the full tables. Speeds from different hosts are not comparable.\n\n" + table(WHO + head, [_who(r) + row(r) for r in g]))
    return "\n".join(out)


def _provenance(runs) -> str:
    rows = []
    for r in runs:
        runs_meta = [x for d in r.get("documents", []) for x in d.get("runs", [])]
        uniq = lambda k: ", ".join(sorted({str(x.get(k)) for x in runs_meta if x.get(k)})) or "not recorded"
        rows.append([r["run_id"], json.dumps(r.get("system") or "not recorded", sort_keys=True)[:200], uniq("model") + " / " + uniq("provider"), uniq("prompt_version"), uniq("schema_version"), _calibration_live(r) + "; checkout file " + _calibration_note(r.get("calibration")) + _calibration_mismatch(r)])
    return table(["Run", "Reader and system", "Model / provider", "Prompt versions", "Schema versions", "Confidence (live /config, then the checkout's calibration.json)"], rows)


SUMMARY_SLOT = "<!-- EVAL: plain-language summary, written after the final runs (put it in docs/evaluation/SUMMARY.md and rerun `make report`) -->"
METHOD_LINKS = "How the numbers are produced: [METHOD.md](METHOD.md) (datasets, metrics, protocol, threats to validity). Machine and serving settings: [HARDWARE.md](HARDWARE.md).\n"


def render_report(results_dir: Path, summary: Path | None = None) -> str:
    """summary: a hand-written file spliced in under 'Summary' (REPORT.md is regenerated, so prose cannot live in it)."""
    note = Path(summary).read_text().strip() if summary and Path(summary).is_file() else SUMMARY_SLOT
    head = f"## Summary\n\n{note}\n"
    runs = []
    for p in sorted(Path(results_dir).glob("*.json")) if Path(results_dir).is_dir() else []:
        try:
            r = json.loads(p.read_text())
            if "run_id" in r and "dataset" in r:
                runs.append(r)
        except json.JSONDecodeError:
            continue
    if not runs:
        return f"# Evaluation report\n\n{METHOD_LINKS}\nNo results: `eval/results/` holds no result files, so this report contains no numbers. Run `make eval`, then `make report`.\n"
    out = ["# Evaluation report\n", METHOD_LINKS, head, f"Everything below this line is rendered by `python -m eval.report` from {len(runs)} result files; no number below was typed by hand (the summary above is hand-written and cites these tables). Synthetic and real datasets are reported separately and never pooled. "
           "Every run names its model, its hardware class (see HARDWARE.md), its build and its concurrency; speeds from different hosts are not comparable. "
           "Every table shows its denominator; intervals are 95% bootstrap percentile intervals (1000 resamples over documents). Synthetic scores are an upper bound: the invoices are cleaner than real ones.\n"]
    for title, pick in (("Synthetic data (generated; templates split dev and test)", lambda r: r["dataset"] not in REAL), ("Real data (public receipts; not pooled with synthetic)", lambda r: r["dataset"] in REAL)):
        sel = [r for r in runs if pick(r)]
        if not sel:
            continue
        out.append(f"## {title}\n")
        docs_runs = [r for r in sel if r.get("kind", "documents") == "documents"]
        for key in sorted({(r["dataset"], r.get("split")) for r in docs_runs}):
            g = [r for r in docs_runs if (r["dataset"], r.get("split")) == key]
            out.append(f"### Run comparison and ablations: {key[0]} {key[1]}\n\nRows are separate runs on the same samples (except a row marked as a subset retry), published runs first; the denominators are shown per row.\n\n" + _comparison(g))
        if any(r.get("kind") in ("streams", "register", "scale") for r in sel):
            out.append(_side_by_side(sel))
        out.append("### Runs\n")
        out += [_run_section(r) for r in docs_runs]
        out += [_streams(r) for r in sel if r.get("kind") == "streams"] + [_register(r) for r in sel if r.get("kind") == "register"] + [_scale(r) for r in sel if r.get("kind") == "scale"]
    old = sorted((Path(results_dir) / "superseded").glob("*.json"))
    if old:
        out.append("## Superseded result files\n\nKept for the record and left out of every table above:\n\n" + "\n".join(f"- `{p.name}` (run {json.loads(p.read_text()).get('run_id')})" for p in old) + "\n")
    out.append("## Provenance\n\nReader and provider versions, prompt versions and the confidence coefficients each run used, as recorded in its result file.\n\n" + _provenance(runs))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m eval.report")
    ap.add_argument("--results", type=Path, default=ROOT / "eval/results")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/evaluation/REPORT.md")
    ap.add_argument("--summary", type=Path, default=ROOT / "docs/evaluation/SUMMARY.md", help="plain-language summary spliced in if the file exists")
    a = ap.parse_args(argv)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(render_report(a.results, a.summary))
    print(a.out)


if __name__ == "__main__":
    main()
