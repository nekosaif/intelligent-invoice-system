import json
import pytest

from pypdf import PdfReader

from eval import scale

SEGS = [{"invoice": "0000", "page_from": 1, "page_to": 2}, {"invoice": "0001", "page_from": 3, "page_to": 3}, {"invoice": "0002", "page_from": 4, "page_to": 6}]
T = {s["invoice"]: {"invoice_number": f"INV-{s['invoice']}", "total": "10.00", "tax": None, "currency": "USD"} for s in SEGS}


def inv(a, b, **f):
    return {"page_from": a, "page_to": b, "fields": f}


def test_match_by_overlap_with_extras_and_unplaced():
    ok = inv(1, 2, invoice_number="INV-0000")
    m = scale.match(SEGS, [inv(1, 1), ok, inv(3, 5), inv(None, None), inv(9, 9)])  # (1,1) overlaps 1 page, ok overlaps 2 -> ok wins; (3,5) straddles 0001 and 0002
    assert m["matched"]["0000"] is ok and m["extra"] == 1 and m["unplaced"] == 2
    assert m["matched"]["0002"]["page_from"] == 3  # 2 pages of 0002 beat 1 page of 0001
    assert "0001" not in m["matched"]


def test_score_counts_every_truth_invoice_and_boundaries():
    good = {"invoice_number": "inv0000", "total": "10", "tax": None, "currency": "usd", "invoice_date": None, "supplier_name": None, "customer_name": None, "subtotal": None}
    s = scale.score(SEGS, {k: {**v, "invoice_date": None, "supplier_name": None, "customer_name": None, "subtotal": None} for k, v in T.items()}, [inv(1, 2, **good)], doc_cuts=[3, 5])
    assert s["n_truth_invoices"] == 3 and s["n_matched"] == 1
    assert s["all_fields_correct"] == 1 / 3 and s["exact_page_range"] == 1 / 3
    assert s["field_accuracy"] == (8 + 2 * 5) / 24  # 0000 all right; unextracted 0001/0002 keep only their 5 null-truth fields (correct_null)
    assert s["per_field"]["total"]["missed"] == 2
    assert s["boundary"]["tp"] == 1 and s["boundary"]["fp"] == 1 and s["boundary"]["fn"] == 1  # truth cuts 3,4; pred 3,5


def test_mib_parsing():
    assert scale._mib("1.5GiB ") == 1536 and scale._mib("200MiB") == 200 and scale._mib("512KiB") == 0.5 and scale._mib("x") is None


def test_build_small_set_stops_at_crossing_invoice(tmp_path):
    m = scale.build(tmp_path, seed=4242, target=3)
    assert m["pages"] >= 3 and m["pages"] - (m["segments"][-1]["page_to"] - m["segments"][-1]["page_from"] + 1) < 3  # the last invoice is the one that crossed
    assert len(PdfReader(tmp_path / "scale_1000.pdf").pages) == m["pages"]
    assert m["truth_cuts"] == [s["page_from"] for s in m["segments"][1:]]
    assert not list(tmp_path.glob("*/scan*.png"))


def test_evaluate_scale_with_fake_api(tmp_path, monkeypatch):
    d = tmp_path / "synth_scale"
    d.mkdir()
    (d / "scale_1000.pdf").write_bytes(b"x")
    (d / "scale_truth.json").write_text(json.dumps({"seed": 1, "pages": 6, "invoices": 3, "truth_cuts": [3, 4], "segments": SEGS}))
    for k, t in T.items():
        (d / k).mkdir()
        (d / k / "truth.json").write_text(json.dumps(t))
    monkeypatch.setattr(scale.MemSampler, "run", lambda self: None)

    class Api:
        timeout_s = 0
        def process_file(self, p):
            return {"status": "completed_with_errors", "error_code": None, "wall_s": 60.0, "server_s": 58.0, "stages": [], "invoices": [inv(1, 2, invoice_number="INV-0000", total="10.00", currency="USD")],
                    "documents": [{"page_from": 1}, {"page_from": 3, "error_code": "extract_failed"}, {"page_from": 4, "error_code": "extract_failed"}]}
    out = scale.evaluate_scale(Api(), tmp_path, 10)
    x = out["scale"]
    assert x["pages_per_min"] == 6.0 and x["failures_by_error_code"] == {"extract_failed": 2} and x["boundary"]["f1"] == 1.0
    assert out["invoice_ids"] == ["0000", "0001", "0002"]


def test_scale_timeout_defaults_to_3_h_and_follows_the_env(tmp_path, monkeypatch):
    seen = []
    class Stop(Exception): pass
    class Api:
        timeout_s = 0
        def process_file(self, p):
            seen.append(self.timeout_s); raise Stop
    d = tmp_path / "synth_scale"; d.mkdir()
    (d / "scale_truth.json").write_text(json.dumps({"segments": []}))
    monkeypatch.setattr(scale.MemSampler, "run", lambda self: None)
    monkeypatch.delenv("EVAL_SCALE_TIMEOUT_H", raising=False)
    for env in (None, "6"):
        if env:
            monkeypatch.setenv("EVAL_SCALE_TIMEOUT_H", env)
        with pytest.raises(Stop):
            scale.evaluate_scale(Api(), tmp_path)
    assert seen == [3 * 3600, 6 * 3600]
