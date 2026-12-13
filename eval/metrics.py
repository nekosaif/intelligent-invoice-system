"""Scoring and statistics. Everything compares normalized values; nothing here touches the network."""
import re
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Literal

import numpy as np
from scipy.optimize import linear_sum_assignment

Outcome = Literal["correct", "wrong", "hallucinated", "missed", "correct_null"]
MONEY = {"subtotal", "tax", "total", "quantity", "unit_price", "amount"}
DATES = {"invoice_date"}
OK_STATUS = {"completed", "completed_with_errors"}
ROW_SIM_MIN = 0.8


def parse_money(v, dot_thousands: bool = False) -> Decimal | None:
    """'1,234.50' -> 1234.50. One separator: ',' + 3 digits is thousands; '.' is a decimal point unless
    dot_thousands (CORD prints Indonesian '60.000' for 60000; only the dataset loaders set it, never the scorer)."""
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = re.sub(r"[^0-9.,-]", "", re.sub(r"^\W*[A-Za-z]+\.", "", str(v)))  # 'Rp. 91,000' / 'Rp.0': the currency's own period is not a separator
    if not re.search(r"\d", s):
        return None
    neg = s.startswith("-") or s.endswith("-")  # '-5.00' and '5.00-'
    s = s.strip("-")
    if s[:1] in ",." and s.count(s[0]) > 1:  # 'RM.12.50' leaves a stray leading separator; '.50' stays 0.50
        s = s[1:]
    s = s.rstrip(".,")
    if neg:
        s = "-" + s
    for a, b in ((".", ","), (",", ".")):  # a is the thousands mark when both appear and a comes first
        if a in s and b in s:
            if s.rfind(a) < s.rfind(b):
                s = s.replace(a, "")
                return _dec(s.replace(b, "."))
    for sep in ",.":
        if sep in s:
            tail = s.rsplit(sep, 1)[1]
            thousands = s.count(sep) > 1 or (len(tail) == 3 and (sep == "," or dot_thousands) and s.lstrip("-").split(sep)[0] not in ("", "0"))
            return _dec(s.replace(sep, "") if thousands else s.replace(sep, ".") if sep == "," else s)
    return _dec(s)


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def normalize(field: str, v) -> str | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if field in MONEY:
        d = parse_money(v)  # unquantized: 10.004 and 10.00 differ; trailing zeros do not
        return (format(d.normalize(), "f").replace("-0", "0") if d == 0 else format(d.normalize(), "f")) if d is not None else str(v).strip().lower()
    if field in DATES:
        try:
            return date.fromisoformat(str(v).strip()[:10]).isoformat()
        except ValueError:
            return str(v).strip().lower()
    s = str(v).casefold()
    if field == "invoice_number":
        return re.sub(r"[\W_]+", "", s)
    if field == "currency":
        return s.strip().upper()
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())  # names and descriptions


def classify(field: str, truth, pred) -> Outcome:
    t, p = normalize(field, truth), normalize(field, pred)
    if t is None:
        return "correct_null" if p is None else "hallucinated"
    if p is None:
        return "missed"
    return "correct" if t == p else "wrong"


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def _f1(p, r):
    return 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)


def prf(outcomes: Sequence[Outcome]) -> dict:
    """None means undefined (empty denominator); the report prints it as n/a."""
    c = Counter(outcomes)
    p = _ratio(c["correct"], c["correct"] + c["wrong"] + c["hallucinated"])
    r = _ratio(c["correct"], c["correct"] + c["wrong"] + c["missed"])
    return {"precision": p, "recall": r, "f1": _f1(p, r), "n": len(outcomes), "hallucinated": c["hallucinated"]}


LINE_COLS = ("description", "quantity", "unit_price", "amount")
LINE_SCORER = 2  # 2: a true positive needs every scored cell (C1); results without "scorer" are legacy description+amount matches


def _cells(t: dict, p: dict) -> dict[str, bool]:
    """Per scored column (truth cell not null): is the predicted cell right? Description by ratio >= 0.8 (OCR-level
    noise), numbers by exact normalized value. A null (refused) prediction is never right."""
    out = {}
    for k in LINE_COLS:
        a, b = normalize(k, t.get(k)), normalize(k, p.get(k))
        if a is not None:
            out[k] = b is not None and (SequenceMatcher(None, a, b).ratio() >= ROW_SIM_MIN if k == "description" else a == b)
    return out


def _aligned(c: dict[str, bool]) -> bool:
    """Same row: the description matches (the amount stands in only when the truth row has no description)."""
    return c.get("description", c.get("amount", False))


def match_line_items(truth: list, pred: list) -> dict:
    """One-to-one assignment (scipy), lexicographic: most full matches, then most description-aligned pairs, then most
    correct cells. A row is a true positive only when every scored cell is right (_cells). Per-column counts: correct
    cells on aligned pairs, over truth cells (recall) and predicted non-null cells (precision); unaligned rows are misses.
    Empty truth (or empty pred) gives recall (or precision) 1.0: nothing was missed (or invented)."""
    tp, cols = 0, {k: {"correct": 0, "n_truth": sum(normalize(k, t.get(k)) is not None for t in truth), "n_pred": sum(normalize(k, p.get(k)) is not None for p in pred)} for k in LINE_COLS}
    if truth and pred:
        c = [[_cells(t, p) for p in pred] for t in truth]
        n = min(len(truth), len(pred))
        mid = n + 1  # one more aligned pair outweighs any sum of cell fractions (each <= 1, at most n pairs)
        top = n * mid + n + 1  # one more full match outweighs any sum of the lower tiers
        w = np.array([[top * (bool(x) and _aligned(x) and all(x.values())) + mid * _aligned(x) + (sum(x.values()) / len(x) if x else 0) for x in r] for r in c])
        for i, j in zip(*linear_sum_assignment(-w)):
            x = c[i][j]
            if _aligned(x):
                tp += all(x.values())
                for k, ok in x.items():
                    cols[k]["correct"] += ok
    p = tp / len(pred) if pred else 1.0
    r = tp / len(truth) if truth else 1.0
    return {"precision": p, "recall": r, "f1": _f1(p, r), "tp": tp, "n_truth": len(truth), "n_pred": len(pred), "columns": cols, "scorer": LINE_SCORER}


def ece(confidences, correct, bins: int = 10) -> float:
    conf, ok = np.asarray(confidences, float), np.asarray(correct, float)
    if not len(conf):
        return 0.0
    idx = np.minimum((conf * bins).astype(int), bins - 1)
    return float(sum(abs(conf[idx == b].mean() - ok[idx == b].mean()) * (idx == b).sum() for b in range(bins) if (idx == b).any()) / len(conf))


def risk_coverage(confidences, correct) -> list[tuple[float, float]]:
    """Accept predictions from most to least confident; (coverage, error rate among accepted)."""
    order = np.argsort(-np.asarray(confidences, float), kind="stable")
    wrong = np.cumsum(~np.asarray(correct, bool)[order])
    return [((k + 1) / len(order), float(wrong[k] / (k + 1))) for k in range(len(order))]


def bootstrap_ci(values: Sequence, n: int = 1000, seed: int = 0, stat: Callable = np.mean) -> tuple[float, float]:
    """Percentile 95% interval of stat over n resamples of values (documents, not fields)."""
    rng, m = np.random.default_rng(seed), len(values)
    if not m:
        return (float("nan"), float("nan"))
    vals = [stat([values[i] for i in rng.integers(0, m, m)]) for _ in range(n)]
    vals = [v for v in vals if v is not None]
    lo, hi = np.percentile(vals, [2.5, 97.5]) if vals else (float("nan"),) * 2
    return float(lo), float(hi)


def boundary_f1(truth: list[int], pred: list[int]) -> dict:
    """truth/pred are cut points: the first page of every document except the first one."""
    t, p = set(truth), set(pred)
    tp = len(t & p)
    pr, rc = (tp / len(p) if p else 1.0), (tp / len(t) if t else 1.0)
    return {"precision": pr, "recall": rc, "f1": _f1(pr, rc), "tp": tp, "fp": len(p - t), "fn": len(t - p)}


def _pcts(xs) -> dict:
    return {"p50": float(np.percentile(xs, 50)), "p95": float(np.percentile(xs, 95)), "n": len(xs)} if len(xs) else {"p50": None, "p95": None, "n": 0}


def resolve_in_run_duplicates(docs: list[dict]) -> list[dict]:
    """A duplicate_of that names a file uploaded earlier IN THIS RUN is a byte-identical copy inside the dataset (SROIE test
    holds three such pairs), not a stale stack. Such a copy is scored with the original's prediction against its own truth,
    and left out of timing, cost and reader counts. Line items have no stored truth, so a copy with line items is resolved
    only when every stored field truth equals the original's. Anything else stays a duplicate (a failure, the run INVALID)."""
    by_file = {(d.get("evidence") or {}).get("file_id"): d for d in docs if d.get("status") != "duplicate" and (d.get("evidence") or {}).get("file_id")}
    out = []
    for d in docs:
        o = by_file.get(d.get("duplicate_of")) if d.get("status") == "duplicate" else None
        same = o is not None and all(o["fields"].get(f, {}).get("truth") == v["truth"] for f, v in d.get("fields", {}).items())
        if o is None or (o.get("line_items") is not None and not same):
            out.append(d)
            continue
        fields = {f: {**v, "pred": (o["fields"].get(f) or {}).get("pred"), "outcome": classify(f, v["truth"], (o["fields"].get(f) or {}).get("pred")),
                      "confidence": (o["fields"].get(f) or {}).get("confidence"), "signals": (o["fields"].get(f) or {}).get("signals") or {}} for f, v in d.get("fields", {}).items()}
        out.append({**d, "status": o["status"], "error_code": o.get("error_code"), "in_run_duplicate_of": o["id"], "fields": fields, "line_items": o.get("line_items"),
                    "n_invoices": o.get("n_invoices"), "issues": o.get("issues", []), "needs_review": o.get("needs_review"),
                    "wall_s": None, "server_s": None, "cold": False, "page_engines": None, "usage": {}, "cost_usd": None, "runs": []})
    return out


def summarize(docs: list[dict]) -> dict:
    """docs: per-document records written by run.py. Failed documents stay in every denominator
    (run.py scores them with no prediction, so they surface as missed fields)."""
    docs = resolve_in_run_duplicates(docs)
    ok = [d.get("status") in OK_STATUS for d in docs]
    out = {"n_documents": len(docs), "n_ok": sum(ok), "n_failed": len(docs) - sum(ok),
           "document_success_rate": _ratio(sum(ok), len(docs)),
           "document_success_ci": bootstrap_ci([float(x) for x in ok]),
           "failures": dict(Counter(d.get("error_code") or "unknown" for d, o in zip(docs, ok) if not o))}
    names = sorted({f for d in docs for f in d.get("fields", {})})
    out["fields"] = {}
    for f in names:
        outs = [d["fields"][f]["outcome"] for d in docs if f in d.get("fields", {})]
        out["fields"][f] = {**prf(outs), "f1_ci": bootstrap_ci(outs, stat=lambda o: prf(o)["f1"])}
    scored = [d for d in docs if d.get("fields")]
    def _all_ok(d):
        li = d.get("line_items")
        return bool(d.get("fields")) and d.get("status") in OK_STATUS and all(x["outcome"] in ("correct", "correct_null") for x in d["fields"].values()) \
            and (li is None or li["tp"] == li["n_truth"] == li["n_pred"])
    allc = [_all_ok(d) for d in docs]
    out["all_fields_correct"] = _ratio(sum(allc), len(docs))
    out["all_fields_correct_ci"] = bootstrap_ci([float(x) for x in allc])
    hal = sum(x["outcome"] == "hallucinated" for d in scored for x in d["fields"].values())
    nulls = sum(x["outcome"] in ("hallucinated", "correct_null") for d in scored for x in d["fields"].values())
    out["hallucination"] = {"count": hal, "null_truth_fields": nulls, "rate": _ratio(hal, nulls),
                            "docs_with_any": sum(any(x["outcome"] == "hallucinated" for x in d["fields"].values()) for d in scored), "n_documents": len(docs)}
    li = [d["line_items"] for d in docs if d.get("line_items")]
    tp, npred, ntruth = (sum(x[k] for x in li) for k in ("tp", "n_pred", "n_truth"))
    lp, lr = (tp / npred if npred else None), (tp / ntruth if ntruth else None)
    strict = bool(li) and all(x.get("scorer") == LINE_SCORER for x in li)
    cols = None
    if strict:
        cols = {}
        for k in LINE_COLS:
            c, nt, np_ = (sum(x["columns"][k][m] for x in li) for m in ("correct", "n_truth", "n_pred"))
            cp, cr = _ratio(c, np_), _ratio(c, nt)
            cols[k] = {"precision": cp, "recall": cr, "f1": _f1(cp, cr), "correct": c, "n_truth": nt, "n_pred": np_}
    out["line_items"] = {"precision": lp, "recall": lr, "f1": _f1(lp, lr), "n_documents": len(li), "n_truth_rows": ntruth, "n_pred_rows": npred,
                         "scorer": LINE_SCORER if strict else ("legacy" if li else None), "columns": cols,
                         "f1_ci": bootstrap_ci([(x["tp"], x["n_pred"], x["n_truth"]) for x in li], stat=lambda s: _f1(*[_ratio(sum(a[0] for a in s), sum(a[i] for a in s)) for i in (1, 2)])) if li else None}
    cp = [(x["confidence"], x["outcome"] == "correct") for d in scored for x in d["fields"].values() if x.get("confidence") is not None and x["outcome"] in ("correct", "wrong", "hallucinated")]
    out["calibration"] = {"n": len(cp), "ece": ece([c for c, _ in cp], [o for _, o in cp]) if cp else None,
                          "risk_coverage": risk_coverage([c for c, _ in cp], [o for _, o in cp]) if cp else []}
    rv = [d["needs_review"] for d in docs if d.get("needs_review") is not None]  # first invoice of each document that produced one
    out["review"] = {"n_needs_review": sum(rv), "n_with_invoice": len(rv), "rate": _ratio(sum(rv), len(rv))}
    out["n_duplicates"] = sum(d.get("status") == "duplicate" for d in docs)  # cached results: not scored as fresh, not timed
    out["n_in_run_duplicates"] = sum(bool(d.get("in_run_duplicate_of")) for d in docs)  # dataset copies, scored with the original's prediction
    out["in_run_duplicate_pairs"] = [(d["in_run_duplicate_of"], d["id"]) for d in docs if d.get("in_run_duplicate_of")]
    timed = [d for d in docs if d.get("wall_s") is not None and d.get("status") != "duplicate"]
    warm = [d for d in timed if not d.get("cold")]
    srv = [d for d in warm if d.get("server_s") is not None]
    out["time_s"] = {"per_document_warm": _pcts([d["wall_s"] for d in warm]),
                     "per_page_warm": _pcts([d["wall_s"] / max(d.get("pages") or 1, 1) for d in warm]),
                     "server_per_document_warm": _pcts([d["server_s"] for d in srv]),
                     "server_per_page_warm": _pcts([d["server_s"] / max(d.get("pages") or 1, 1) for d in srv]),
                     "cold_documents": [d["wall_s"] for d in timed if d.get("cold")]}
    costs = [d["cost_usd"] for d in docs if d.get("cost_usd") is not None]
    out["cost"] = {"mean_per_document_usd": float(np.mean(costs)) if costs else None, "n_documents_with_cost": len(costs),
                   "mean_input_tokens": _mean(d.get("usage", {}).get("input_tokens") for d in docs), "mean_output_tokens": _mean(d.get("usage", {}).get("output_tokens") for d in docs)}
    return out


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return float(np.mean(xs)) if xs else None
