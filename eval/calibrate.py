"""Fit the confidence model on the synthetic development split.

    python -m eval.calibrate [--results eval/results] [--out services/core/src/docintel/pipeline/calibration.json] [--cv 5]

Reads only result files that are complete, config-checked, documents runs of synth / synth_scan on split dev, in the
baseline arm (the live config differs from the local defaults in nothing: no ablation, text_image or reader arm, whatever
--ablation said), with no duplicate document (a cached result of an earlier upload), and of the current pipeline build: the
config.build_id of the newest such file (/config reports it from core round CE1 on; files without one are skipped). Every
other file is listed as skipped. Each predicted (non-null) field is one row: features are the
field_meta[field].signals recorded by the pipeline (missing = 0), the label is "the prediction was correct".

--cv K picks the regularisation by K-fold cross-validation grouped by sample id (synth and synth_scan share ids, so the
clean and scanned copies of one invoice always land in the same fold) and prints the out-of-fold ECE.
Refuses to write when grounded_exact < 0, disagree > 0 or arith_fail > 0: a sign-inverted coefficient is a data problem
(too few or confounded rows), not a model to ship. Also writes ocr_conf_neutral, the mean ocr_conf of OCR-sourced rows
(contracts R15: the value used for a reader whose span confidences are synthetic).

The worker reads calibration.json from inside its image: rebuild the core image and recreate the worker after writing it.
"""
import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.model_selection import GroupKFold

from eval.metrics import ece
from eval.run import arm

FEATURES = ["grounded_exact", "grounded_fuzzy", "inferred", "ocr_conf", "agree", "disagree", "arith_ok", "arith_fail", "source_text_layer", "source_sheet", "ambiguous"]
SIGNS = {"grounded_exact": 1, "disagree": -1, "arith_fail": -1}  # sanity: these must not point the wrong way
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "services/core/src/docintel/pipeline/calibration.json"
DEFAULT_OCR_CONF_NEUTRAL = 0.85  # the pipeline's fallback (confidence.DEFAULT_OCR_CONF_NEUTRAL)
CAP = 0.60  # confidence.INFERRED_CAP and AMBIGUOUS_CAP


def _version(r: dict) -> str | None:
    return (r.get("config") or {}).get("build_id")


def select(results_dir: Path) -> tuple[list[dict], list[str]]:
    """(eligible results of the current pipeline version, reasons for every skipped file)."""
    ok, skipped = [], []
    for p in sorted(results_dir.glob("*.json")):
        r = json.loads(p.read_text())
        why = ("not synth dev" if r.get("dataset") not in ("synth", "synth_scan") or r.get("split") != "dev" else
               "incomplete" if not r.get("complete") else
               "config not checked" if not r.get("config_checked") or not r.get("config") else
               f"not the baseline arm ({arm(r['config'])})" if arm(r["config"]) != "baseline" else
               f"{n} duplicate document(s): not a fresh run" if (n := sum(d.get("status") == "duplicate" for d in r.get("documents", []))) else
               "no config.build_id (the core reports it from round CE1 on)" if not _version(r) else None)
        if why:
            skipped.append(f"{p.name}: {why}")
        else:
            ok.append(r | {"_file": p.name})
    if ok:
        cur = _version(max(ok, key=lambda r: r.get("started_at") or ""))
        skipped += [f"{r['_file']}: another pipeline build ({_version(r)})" for r in ok if _version(r) != cur]
        ok = [r for r in ok if _version(r) == cur]
    return ok, skipped


def rows(results: list[dict]):
    """(features, correct, recorded confidence, sample id: the CV group) per predicted field."""
    for r in results:
        for d in r.get("documents", []):
            for f in d.get("fields", {}).values():
                if f.get("outcome") in ("correct", "wrong", "hallucinated"):
                    yield [float(f.get("signals", {}).get(k, 0) or 0) for k in FEATURES], f["outcome"] == "correct", f.get("confidence"), d["id"]


def _pipeline_conf(m, X):
    """The pipeline's own scoring rules (confidence.score): no grounding status -> 0, inferred or ambiguous capped at 0.60."""
    i = {k: n for n, k in enumerate(FEATURES)}
    p = m.predict_proba(X)[:, 1]
    p = np.where((X[:, i["inferred"]] > 0) | (X[:, i["ambiguous"]] > 0), np.minimum(p, CAP), p)
    return np.where(X[:, i["grounded_exact"]] + X[:, i["grounded_fuzzy"]] + X[:, i["inferred"]] > 0, p, 0.0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m eval.calibrate")
    ap.add_argument("--results", type=Path, default=Path(__file__).resolve().parent / "results")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--cv", type=int, default=0, help="K-fold cross-validation (grouped by document) to choose the regularisation; 0 = alpha 1.0")
    a = ap.parse_args(argv)
    if not a.out.parent.is_dir():
        raise SystemExit(f"{a.out.parent} does not exist: the pipeline task creates it; not creating it here")
    results, skipped = select(a.results)
    for s in skipped:
        print(f"skipped {s}")
    if not results:
        raise SystemExit("no eligible result file: calibration needs complete, config-checked, duplicate-free baseline synth dev runs whose config has a build_id (core round CE1). Run `make eval` on the dev split first")
    data = list(rows(results))
    y = np.array([lab for _, lab, _, _ in data])
    if len(set(y.tolist())) < 2:
        raise SystemExit(f"need both correct and incorrect predictions from complete baseline synthetic dev runs to fit; found {len(y)} rows in {len(results)} files. Run `make eval` on the dev split first")
    X, groups = np.array([x for x, _, _, _ in data]), [g for *_, g in data]
    alpha, oof = 1.0, None
    if a.cv:
        if len(set(groups)) < a.cv:
            raise SystemExit(f"only {len(set(groups))} documents with a predicted field, too few for --cv {a.cv} (one document per fold at least): use a smaller --cv or more dev documents")
        folds = list(GroupKFold(n_splits=a.cv).split(X, y, groups))
        best = None
        for al in (0.01, 0.1, 1.0, 10.0, 100.0):
            pred = np.zeros(len(y))
            for tr, te in folds:
                m = LogisticRegression(alpha=al, max_iter=1000).fit(X[tr], y[tr])
                pred[te] = _pipeline_conf(m, X[te])
            loss = log_loss(y, np.clip(pred, 1e-6, 1 - 1e-6))
            print(f"  cv alpha {al:<6} log loss {loss:.4f}")
            if best is None or loss < best[0]:
                best = (loss, al, pred)
        _, alpha, oof = best
    m = LogisticRegression(alpha=alpha, max_iter=1000).fit(X, y)
    coef = dict(zip(FEATURES, m.coef_[0]))
    var = dict(zip(FEATURES, X.var(axis=0)))
    A = np.column_stack([np.ones(len(X)), X])
    def unidentified(j):  # the column is the intercept plus a combination of the others: only the L2 penalty sets its value
        o = np.delete(A, j + 1, axis=1)
        return bool(np.abs(X[:, j] - o @ np.linalg.lstsq(o, X[:, j], rcond=None)[0]).max() < 1e-9)
    free = {k: unidentified(j) for j, k in enumerate(FEATURES)}
    for k in FEATURES:
        print(f"  {k:18s} coef {coef[k]:+.3f}  variance {var[k]:.4f}" + ("  (constant on this data: coefficient not identified)" if var[k] == 0 else
                                                                         "  (collinear with the intercept and other signals: coefficient not identified)" if free[k] else ""))
    bad = [f"{k} {coef[k]:+.3f}" + (" (not identified on this data)" if free[k] else "") for k, sign in SIGNS.items() if coef[k] * sign < 0]
    if bad:
        raise SystemExit(f"refusing to write {a.out}: sign-inverted coefficients ({', '.join(bad)}); the data cannot support this fit (check for duplicates, too few rows, a confounded or collinear signal)")
    oc = X[:, FEATURES.index("ocr_conf")]
    src = (X[:, FEATURES.index("source_text_layer")] == 0) & (X[:, FEATURES.index("source_sheet")] == 0) & (oc > 0)  # ponytail: ocr_conf 0 = no OCR span behind the value (or no signals recorded)
    neutral = float(oc[src].mean()) if src.any() else DEFAULT_OCR_CONF_NEUTRAL
    out = {"bias": float(m.intercept_[0]), **{k: float(c) for k, c in coef.items()}, "ocr_conf_neutral": neutral, "fitted": True}
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(f"fitted on {len(y)} predicted fields ({int(y.sum())} correct) from {len(results)} result files, alpha {alpha} -> {a.out}")
    print(f"ocr_conf_neutral {neutral:.4f} " + (f"(mean of {int(src.sum())} OCR-sourced rows)" if src.any() else "(no OCR-sourced rows: the pipeline default)"))
    rec = [(c, lab) for _, lab, c, _ in data if c is not None]
    print(f"ECE before (confidence the pipeline recorded, n={len(rec)}): {ece([c for c, _ in rec], [l for _, l in rec]):.4f}")
    print(f"ECE after, in-sample (refit coefficients, pipeline rules, n={len(y)}): {ece(list(_pipeline_conf(m, X)), y):.4f}")
    if oof is not None:
        print(f"ECE after, out-of-fold ({a.cv} folds by document, n={len(y)}): {ece(list(oof), y):.4f}")
    print("now rebuild the core image and recreate the worker: it reads calibration.json from inside the image")


if __name__ == "__main__":
    main()
