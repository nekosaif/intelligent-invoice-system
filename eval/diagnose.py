"""Read-only diagnosis of the final result files (no network, no stack): why fields were missed, what grounding refused,
where scans lose line items, and why documents go to review. Every count prints its denominator and example ids.

    python -m eval.diagnose [--results eval/results] > docs/evaluation/DIAGNOSTICS.txt
"""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from eval.metrics import OK_STATUS, normalize, parse_money, resolve_in_run_duplicates

ROOT = Path(__file__).resolve().parents[1]
FINAL = {"synth": "synth-test-local-baseline-final-2", "latency": "synth-test-local-baseline-final-latency-", "synth_scan": "synth_scan-test-local-baseline-final-2", "no_grounding": "synth-test-local-grounding_mode-off",
         "no_second_reader": "synth-test-local-second_reader-off", "text_only": "synth_scan-test-local-extract_send_images-never", "cord": "cord-test-local-baseline-final",
         "sroie": "sroie-test-local-baseline-final"}


def cause(f: str, v: dict, inv: dict | None) -> str:
    """One label per scored field: correct, correct_null, hallucinated, wrong, or why it is missing."""
    o = v["outcome"]
    if o != "missed":
        return o
    if inv is None:
        return "missed: no invoice"
    rej = ((inv.get("meta") or {}).get(f) or {}).get("rejected")
    if not rej:
        return "missed: model returned null"
    if normalize(f, rej.get("value")) == normalize(f, v["truth"]):
        return f"missed: grounding refused a CORRECT value ({rej.get('reason')})"
    t, r = parse_money(v["truth"]), parse_money(rej.get("value")) if f in ("subtotal", "tax", "total") else None
    if t is not None and r is not None and r * 1000 == t:
        return f"missed: grounding refused a wrong value 1000x too small ({rej.get('reason')})"
    return f"missed: grounding refused a wrong value ({rej.get('reason')})"


def _inv(d):
    invs = (d.get("evidence") or {}).get("invoices") or []
    return invs[0] if invs and d.get("status") in OK_STATUS else None


def causes(docs: list[dict]) -> dict:
    out: dict = defaultdict(lambda: defaultdict(list))
    for d in docs:
        for f, v in d.get("fields", {}).items():
            out[f][cause(f, v, _inv(d))].append(d["id"])
    return out


def print_causes(name: str, docs: list[dict]) -> None:
    print(f"\n## Field outcomes by cause: {name} (n={len(docs)} documents; ids in brackets, first 8)\n")
    for f, cs in sorted(causes(docs).items()):
        n_truth = sum(len(ids) for c, ids in cs.items() if c not in ("correct_null", "hallucinated"))
        print(f"{f} ({n_truth} documents with a truth value):")
        for c, ids in sorted(cs.items(), key=lambda kv: -len(kv[1])):
            print(f"  {len(ids):4d}  {c}  [{', '.join(ids[:8])}]")


def paired(name_a: str, a: dict, name_b: str, b: dict) -> None:
    """Same documents, two runs: per field, which run got it right, and what run a did where only run b was right."""
    print(f"\n## Paired by document: {name_a} vs {name_b} (n={len(a)} documents in both)\n")
    for f in sorted(next(iter(a.values()))["fields"]):
        ok = lambda d: d["fields"][f]["outcome"] in ("correct", "correct_null")
        both = sum(ok(a[i]) and ok(b[i]) for i in a)
        only_a = [i for i in a if ok(a[i]) and not ok(b[i])]
        only_b = [i for i in a if ok(b[i]) and not ok(a[i])]
        why = Counter(cause(f, a[i]["fields"][f], _inv(a[i])) for i in only_b)
        why_b = Counter(cause(f, b[i]["fields"][f], _inv(b[i])) for i in only_a)
        print(f"{f}: both right {both}; only {name_a} right {len(only_a)} [{', '.join(only_a[:8])}] (in {name_b}: {dict(why_b)}); "
              f"only {name_b} right {len(only_b)} [{', '.join(only_b[:8])}] (in {name_a}: {dict(why)})")


def prevented(base: dict, off: dict) -> None:
    """Grounding refusals in the baseline, judged by what the ungrounded arm stored for the same field and document."""
    print("\n## What the baseline's grounding refusals would have stored (judged by the no_grounding arm on the same document)\n")
    c, ex = Counter(), defaultdict(list)
    for i, d in base.items():
        inv = _inv(d)
        for f, v in d["fields"].items():
            rej = (((inv or {}).get("meta") or {}).get(f) or {}).get("rejected")
            if not rej or v["pred"] is not None:
                continue
            k = ("refused value was correct" if normalize(f, rej.get("value")) == normalize(f, v["truth"]) else "refused value was wrong") + "; no_grounding stored: " + off[i]["fields"][f]["outcome"]
            c[k] += 1
            ex[k].append(f"{i}:{f}")
    for k, n in c.most_common():
        print(f"  {n:4d}  {k}  [{', '.join(ex[k][:8])}]")
    for name, run in (("baseline", base), ("no_grounding", off)):
        h = [f"{i}:{f}={v['pred']}" for i, d in run.items() for f, v in d["fields"].items() if v["outcome"] == "hallucinated"]
        print(f"  hallucinated fields, {name}: {len(h)} [{', '.join(h)}]")


def quantity_cells(base: dict, off: dict, data: Path) -> None:
    """Line-item quantity cells, baseline vs no_grounding, rows aligned by description (rows whose description repeats
    within an invoice are skipped). Truth from data/synth/<id>/truth.json."""
    c, ex = Counter(), defaultdict(set)
    for i in base:
        tp = data / "synth" / i / "truth.json"
        if not tp.is_file():
            return print(f"\n(quantity cells skipped: {tp} not found)")
        truth = json.loads(tp.read_text()).get("line_items") or []
        key = lambda r: normalize("description", r.get("description"))
        rows = lambda d: {key(r): r for r in ((d.get("evidence") or {}).get("invoices") or [{}])[0].get("line_items") or []}
        rb, ro, keys = rows(base[i]), rows(off[i]), Counter(key(r) for r in truth)
        for r in truth:
            k = key(r)
            if keys[k] > 1 or k not in rb or k not in ro:
                c["skipped (repeated or unaligned description)"] += 1
                continue
            t = normalize("quantity", r.get("quantity"))
            st = lambda q: "right" if normalize("quantity", q) == t else "null" if normalize("quantity", q) is None else "wrong"
            note = ",".join(n for n in (rb[k].get("meta") or {}).get("notes") or [] if isinstance(n, str) and n.startswith("quantity")) or "no note"
            lab = f"baseline {st(rb[k].get('quantity'))} ({note}); no_grounding {st(ro[k].get('quantity'))}"
            c[lab] += 1
            ex[lab].add(i)
    print(f"\n## Line-item quantity cells: baseline vs no_grounding ({sum(c.values())} truth rows)\n")
    for k, n in c.most_common():
        print(f"  {n:5d}  {k}  documents: {len(ex[k])} [{', '.join(sorted(ex[k])[:8])}]")


def line_items(name: str, docs: list[dict], clean: dict | None = None) -> None:
    li = [(d, d["line_items"]) for d in docs if d.get("line_items")]
    t, p, tp = (sum(x[k] for _, x in li) for k in ("n_truth", "n_pred", "tp"))
    fewer = [d["id"] for d, x in li if x["n_pred"] < x["n_truth"]]
    zero = [d["id"] for d, x in li if x["n_pred"] == 0 and x["n_truth"]]
    more = [d["id"] for d, x in li if x["n_pred"] > x["n_truth"]]
    full = sum(x["tp"] == x["n_truth"] == x["n_pred"] for _, x in li)
    print(f"\n## Line items: {name} (n={len(li)} documents, {t} truth rows, {p} predicted rows, {tp} fully correct rows)\n")
    print(f"  documents with every row right: {full}; with fewer rows than truth: {len(fewer)} [{', '.join(fewer[:8])}]; with none: {len(zero)} [{', '.join(zero[:8])}]; with more: {len(more)} [{', '.join(more[:8])}]")
    print(f"  rows missing (truth minus predicted, summed over documents with fewer rows): {sum(x['n_truth'] - x['n_pred'] for _, x in li if x['n_pred'] < x['n_truth'])}")
    notes = Counter(n for d in docs for inv in ((d.get("evidence") or {}).get("invoices") or [])[:1] for r in inv.get("line_items") or [] for n in (r.get("meta") or {}).get("notes") or [] if isinstance(n, str))
    print(f"  line-item notes (first invoice per document): {dict(notes.most_common(8))}")
    by_pages = defaultdict(lambda: [0, 0, 0])
    for d, x in li:
        b = by_pages[d.get("pages")]
        b[0] += 1; b[1] += x["n_truth"]; b[2] += x["tp"]
    print("  row recall by page count: " + "; ".join(f"{k} page(s): {v[0]} docs, {v[2]}/{v[1]} = {v[2] / v[1]:.3f}" for k, v in sorted(by_pages.items()) if v[1]))
    if clean:
        same = [i for i, x in ((d["id"], x) for d, x in li) if clean[i]["line_items"]["tp"] == clean[i]["line_items"]["n_truth"] == clean[i]["line_items"]["n_pred"]]
        lost = [i for i in same if not next(x["tp"] == x["n_truth"] == x["n_pred"] for d, x in li if d["id"] == i)]
        print(f"  of {len(same)} documents whose line items were fully right on the clean PDF, {len(lost)} are not fully right on the scan")


def review(name: str, docs: list[dict]) -> None:
    rv = [d for d in docs if d.get("needs_review") is not None]
    open_ = lambda d: [i for i in d.get("issues") or [] if not i.get("resolved_at") and i.get("severity") in ("error", "warning")]
    codes = Counter(c for d in rv for c in {i["code"] for i in open_(d)})
    miss = Counter(i.get("field") for d in rv for i in open_(d) if i["code"] == "missing_field" and i.get("severity") == "error")
    no_low = sum(any(i["code"] != "low_confidence" for i in open_(d)) for d in rv if d["needs_review"])
    no_miss = sum(any(i["code"] != "missing_field" for i in open_(d)) for d in rv if d["needs_review"])
    print(f"\n## Review: {name} ({sum(d['needs_review'] for d in rv)} of {len(rv)} documents with an invoice need review)\n")
    print(f"  documents with an open error/warning of each code: {dict(codes.most_common())}")
    print(f"  required fields reported missing (error): {dict(miss.most_common())}")
    print(f"  still in review if low_confidence were ignored: {no_low}; if missing_field were ignored: {no_miss}")


def rerun(base: dict, again: dict) -> None:
    """The same held-out documents scored twice under the baseline arm (the latency run repeats the first 20 at concurrency 1)."""
    ids = [i for i in again if i in base]
    flips = [f"{i}:{f} {base[i]['fields'][f]['outcome']}->{again[i]['fields'][f]['outcome']}" for i in ids for f in base[i]["fields"] if base[i]["fields"][f]["outcome"] != again[i]["fields"][f]["outcome"]]
    li = [f"{i} {base[i]['line_items']['tp']}/{base[i]['line_items']['n_pred']}->{again[i]['line_items']['tp']}/{again[i]['line_items']['n_pred']} (truth {base[i]['line_items']['n_truth']})"
          for i in ids if (base[i]["line_items"]["tp"], base[i]["line_items"]["n_pred"]) != (again[i]["line_items"]["tp"], again[i]["line_items"]["n_pred"])]
    print(f"\n## Rerun spread: synth baseline (concurrency 12) vs latency run (concurrency 1), same build and arm ({len(ids)} documents, {sum(len(base[i]['fields']) for i in ids)} header outcomes)\n")
    print(f"  header outcomes that changed: {len(flips)} {flips}")
    print(f"  documents whose line items changed (fully correct rows / predicted rows): {len(li)} {li}")


def splits(name: str, docs: list[dict]) -> None:
    lost = [d for d in docs if d["line_items"] and d["line_items"]["n_pred"] < d["line_items"]["n_truth"]]
    later = lambda d: sum(len(inv.get("line_items") or []) for inv in ((d.get("evidence") or {}).get("invoices") or [])[1:])
    print(f"\n## Over-splitting: {name} ({len(docs)} documents)\n")
    print(f"  documents by invoices produced: {dict(Counter(d.get('n_invoices') for d in docs))}; with an open uncertain_split issue: {sum(any(i['code'] == 'uncertain_split' for i in d.get('issues') or []) for d in docs)}")
    print(f"  of {len(lost)} documents with fewer rows than truth ({sum(d['line_items']['n_truth'] - d['line_items']['n_pred'] for d in lost)} rows missing), "
          f"{sum(d.get('n_invoices', 1) > 1 for d in lost)} were split into several invoices, holding {sum(later(d) for d in lost)} rows outside the scored first invoice")


def register(results: Path) -> None:
    for f in sorted(results.glob("register-*.json")):
        r = json.loads(f.read_text())
        print(f"\n## Register: {f.name} ({r.get('n_injected')} injected, {r.get('n_clean')} non-injected invoices)\n")
        for x in r.get("items", []):
            if x["got"] != x["expected"]:
                print(f"  not detected: {x['invoice_number']} ({x['kind']}): expected {x['expected']}, got {x['got']}")
        inj = {x["invoice_number"] for x in r.get("items", [])}
        for x in r.get("reconciliation_items", []):
            if x["invoice_number"] not in inj and x["outcome"] != "match":
                print(f"  not attributed to an injected row: {x['outcome']} register {x['left_number']} / PDF {x['right_number']} diffs {x['diffs']}")


def load(results: Path) -> dict:
    out = {}
    for k, prefix in FINAL.items():
        hit = sorted(p for p in results.glob(prefix + "*.json") if "latency" not in p.name or "latency" in prefix)
        if hit:
            out[k] = {d["id"]: d for d in resolve_in_run_duplicates(json.loads(hit[-1].read_text())["documents"])}  # dataset copies scored as in the report
            for d in out[k].values():
                if d.get("in_run_duplicate_of"):  # its prediction is the original's: so is its evidence
                    d["evidence"] = out[k][d["in_run_duplicate_of"]]["evidence"]
            print(f"{k}: {hit[-1].name} ({len(out[k])} documents)")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m eval.diagnose")
    ap.add_argument("--results", type=Path, default=ROOT / "eval/results")
    ap.add_argument("--data", type=Path, default=ROOT / "data")
    a = ap.parse_args(argv)
    r = load(a.results)
    for k in ("cord", "sroie", "synth", "synth_scan", "no_grounding"):
        if k in r:
            print_causes(k, list(r[k].values()))
    if {"synth", "synth_scan"} <= r.keys():
        paired("synth_scan", r["synth_scan"], "synth", r["synth"])
        line_items("synth (clean PDF)", list(r["synth"].values()))
        line_items("synth_scan", list(r["synth_scan"].values()), r["synth"])
        splits("synth_scan", list(r["synth_scan"].values()))
    if "text_only" in r:
        line_items("synth_scan text_only", list(r["text_only"].values()), r.get("synth"))
    if {"synth", "no_grounding"} <= r.keys():
        paired("synth", r["synth"], "no_grounding", r["no_grounding"])
        prevented(r["synth"], r["no_grounding"])
        line_items("no_grounding", list(r["no_grounding"].values()))
        quantity_cells(r["synth"], r["no_grounding"], a.data)
    if {"synth", "latency"} <= r.keys():
        rerun(r["synth"], r["latency"])
    if {"synth", "no_second_reader"} <= r.keys():
        paired("synth", r["synth"], "no_second_reader", r["no_second_reader"])  # the run-to-run noise reference: grounding is on in both
    for k in ("cord", "sroie", "synth", "synth_scan"):
        if k in r:
            review(k, list(r[k].values()))
    register(a.results)


if __name__ == "__main__":
    main()
