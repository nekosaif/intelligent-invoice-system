import json
import sys

import pytest

from eval import calibrate, run
from eval.datasets import Sample
from eval.report import render_report
from eval.synth.generate import generate

TRUTH = {"invoice_number": "INV-1", "invoice_date": "2025-01-02", "supplier_name": "Acme", "customer_name": None, "subtotal": "10.00", "tax": "1.00", "total": "11.00", "currency": "USD", "pages": 1,
         "line_items": [{"description": "Pen", "quantity": "1", "unit_price": "10.00", "amount": "10.00"}]}
FIELDS = ["invoice_number", "customer_name", "total", "line_items"]


def sample(i=0):
    return Sample(id=str(i), files=[], truth=TRUTH, scored_fields=FIELDS, split="dev")


class FakeApi:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)

    def process(self, sample):
        return self.outcomes.pop(0)


GOOD = {"status": "completed", "error_code": None, "runs": [{"provider": "local", "model": "m", "prompt_version": "p1", "usage": {"input_tokens": 100, "output_tokens": 10, "cost_usd": 0.0}}],
        "invoices": [{"fields": {"invoice_number": "inv 1", "customer_name": "Hallucinated Ltd", "total": "11"}, "line_items": TRUTH["line_items"],
                      "meta": {"invoice_number": {"confidence": 0.9, "signals": {"grounded_exact": 1, "agree": 1}}, "customer_name": {"confidence": 0.8, "signals": {}}, "total": {"confidence": 0.95, "signals": {"arith_ok": 1}}}}]}
FAIL = {"status": "failed", "error_code": "ocr_timeout", "runs": [], "invoices": []}


def test_evaluate_scores_and_keeps_failures():
    docs = run.evaluate(FakeApi([GOOD, FAIL]), [sample(0), sample(1)], provider="local")
    a, b = docs
    assert {k: v["outcome"] for k, v in a["fields"].items()} == {"invoice_number": "correct", "customer_name": "hallucinated", "total": "correct"} | {}
    assert a["line_items"]["tp"] == 1 and a["usage"]["input_tokens"] == 100 and a["cold"] and not b["cold"]
    assert b["status"] == "failed" and b["error_code"] == "ocr_timeout" and b["fields"]["total"]["outcome"] == "missed" and b["fields"]["customer_name"]["outcome"] == "correct_null"
    assert b["line_items"]["n_pred"] == 0 and b["line_items"]["n_truth"] == 1


def test_local_run_aborts_if_system_reports_cloud_provider():
    cloud = {**GOOD, "runs": [{**GOOD["runs"][0], "provider": "claude"}]}
    with pytest.raises(SystemExit, match="claude"):
        run.evaluate(FakeApi([cloud]), [sample()], provider="local")


def test_claude_provider_needs_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("EVAL_ALLOW_PAID", raising=False)
    with pytest.raises(SystemExit, match="EVAL_ALLOW_PAID"):
        run.main(["--dataset", "synth", "--split", "dev", "--provider", "claude"])


def test_dry_run_needs_no_system(tmp_path, capsys):
    generate(tmp_path / "synth", n=30, seed=7)
    run.main(["--dataset", "synth", "--split", "dev", "--limit", "3", "--dry-run", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert "documents: 3" in out and "input_tokens" in out and "cost_usd: 0.00" in out
    run.main(["--dataset", "synth", "--split", "dev", "--dry-run", "--data-dir", str(tmp_path), "--provider", "claude"])
    opus = capsys.readouterr().out
    assert "cost_usd: 0.00" not in opus
    run.main(["--dataset", "synth", "--split", "dev", "--dry-run", "--data-dir", str(tmp_path), "--provider", "claude", "--model", "claude-fable-5-2"])
    cost = lambda o: float(o.split("cost_usd: ")[1])
    assert cost(capsys.readouterr().out) == pytest.approx(cost(opus) * 2, rel=0.05)  # printed to cents  # fable is exactly 2x opus ($8/$40 vs $4/$20)


CFG = {**run.BASELINE, "calibration_fitted": True, "prompt_versions": {"extract": "p1"}, "models": {"extract": "m"}, "build_id": "b1"}


def fake_result(path, dataset="synth", with_signals=True, outcomes=(GOOD, FAIL, GOOD), **over):
    docs = run.evaluate(FakeApi(list(outcomes)), [sample(i) for i in range(len(outcomes))], provider="local")
    r = {"run_id": path.stem, "kind": "documents", "dataset": dataset, "split": "dev" if dataset == "synth" else "test", "provider": "local", "ocr": "auto", "ablation": "none",
         "command": f"python -m eval.run --dataset {dataset}", "complete": True, "config_checked": True, "config": CFG, "started_at": "2026-12-13T08:00:00+00:00",
         "system": {"reader": "rapidocr 1.0"}, "calibration": {"fitted": True, "bias": -1.0}, "documents": docs}
    path.write_text(json.dumps(r | over))


def test_report_renders_from_results_only(tmp_path):
    fake_result(tmp_path / "a.json", "synth")
    fake_result(tmp_path / "b.json", "cord")
    md = render_report(tmp_path)
    assert "No results" not in md
    assert md.index("Synthetic") < md.index("Real") and "pooled" in md
    assert "n=3" in md and "[" in md and "python -m eval.run --dataset cord" in md and "ocr_timeout" in md and "rapidocr 1.0" in md and "p1" in md


def test_report_stub_when_dir_has_no_json(tmp_path):
    assert "No results" in render_report(tmp_path)


def test_calibrate_writes_fitted_json(tmp_path, monkeypatch):
    fake_result(tmp_path / "a.json", "synth")
    out = tmp_path / "calibration.json"
    calibrate.main(["--results", str(tmp_path), "--out", str(out)])
    c = json.loads(out.read_text())
    assert c["fitted"] is True and set(c) == {"bias", "grounded_exact", "grounded_fuzzy", "inferred", "ocr_conf", "agree", "disagree", "arith_ok", "arith_fail", "source_text_layer", "source_sheet", "ambiguous", "ocr_conf_neutral", "fitted"}
    assert c["ocr_conf_neutral"] == 0.85  # no OCR-sourced rows: the pipeline default


def test_calibrate_refuses_missing_directory(tmp_path):
    fake_result(tmp_path / "a.json", "synth")
    with pytest.raises(SystemExit, match="does not exist"):
        calibrate.main(["--results", str(tmp_path), "--out", str(tmp_path / "nope" / "calibration.json")])


def test_check_config_refuses_mismatched_ablation_or_provider():
    base = {"provider": "local", "extract_send_images": "ocr_pages", "second_reader": "always", "grounding_mode": "on", "ocr_engine": "rapidocr"}
    run.check_config(base, "none", "local", "auto")
    run.check_config({**base, "extract_send_images": "never"}, "text_only", "local", "rapidocr")
    run.check_config({**base, "extract_send_images": "always"}, "text_image", "local", "auto")
    for cfg, abl, prov in [(base, "text_only", "local"), ({**base, "second_reader": "off"}, "none", "local"), (base, "none", "claude"), ({**base, "grounding_mode": "off"}, "text_only", "local"),
                           ({**base, "extract_send_images": "always"}, "none", "local"), (base, "text_image", "local")]:  # I9: the text+image arm is not the baseline
        with pytest.raises(SystemExit, match="does not match"):
            run.check_config(cfg, abl, prov, "auto")


def test_duplicate_upload_is_invalid_not_scored_fresh():
    dup = {**GOOD, "duplicate_of": "abc", "server_s": 0.2}
    (d,) = run.evaluate(FakeApi([dup]), [sample()], provider="local")
    assert d["status"] == "duplicate" and d["error_code"] == "duplicate_of" and d["fields"]["total"]["outcome"] == "missed"


def test_report_flags_duplicates(tmp_path):
    fake_result(tmp_path / "a.json", "synth")
    r = json.loads((tmp_path / "a.json").read_text())
    r["documents"][0]["status"] = "duplicate"
    (tmp_path / "a.json").write_text(json.dumps(r))
    assert "INVALID RUN: 1 of 3" in render_report(tmp_path)


def test_server_seconds_from_file_detail():
    from eval.client import Api
    f = {"created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:03.500Z", "stages": []}
    assert Api.server_seconds(f) == 3.5 and Api.server_seconds({}) is None


@pytest.mark.parametrize("name", ["claude", "anything"])
def test_any_non_local_provider_needs_opt_in(monkeypatch, name):
    monkeypatch.delenv("EVAL_ALLOW_PAID", raising=False)
    with pytest.raises(SystemExit):
        run.main(["--dataset", "synth", "--provider", "claude"])


def test_non_local_provider_reported_during_local_run_aborts():
    odd = {**GOOD, "runs": [{**GOOD["runs"][0], "provider": "openai"}]}
    with pytest.raises(SystemExit, match="openai"):
        run.evaluate(FakeApi([odd]), [sample()], provider="local")


def test_register_limit_uploads_a_filtered_register_and_rejects_failed_upload(tmp_path):
    base = tmp_path / "synth"
    from pypdf import PdfWriter
    nums = ["A-1", "B-2", "C-3"]
    for i, n in enumerate(nums):
        d = base / f"{i:04d}"
        d.mkdir(parents=True)
        w = PdfWriter(); w.add_blank_page(10, 10); w.write(d / "clean.pdf")
        (d / "truth.json").write_text(json.dumps({"invoice_number": n}))
    (base / "register.xlsx").write_bytes(b"x")
    (base / "register.csv").write_text("invoice_number,total\nA-1,5\nC-3,6\nREG-1,7\n")
    (base / "register_mismatches.json").write_text(json.dumps([{"kind": "total_changed", "invoice_number": "A-1", "sample": "0000"}, {"kind": "row_removed", "invoice_number": "B-2", "sample": "0001"},
                                                               {"kind": "row_removed", "invoice_number": "C-3", "sample": "0002"}, {"kind": "row_added", "invoice_number": "REG-1", "sample": None}]))
    seen = {}

    class Api:
        def upload(self, p):
            seen[p.name] = p.read_text() if p.suffix == ".csv" else None
            return {"id": p.name}
        def wait(self, i): return {"id": i, "status": "completed"}
        def reconcile(self, l, r): return [{"invoice_number": "A-1", "outcome": "mismatch"}, {"invoice_number": "REG-1", "outcome": "missing_right"}, {"invoice_number": "C-3", "outcome": "missing_right"}]  # C-3 is outside the limit

    out = run.evaluate_register(Api(), tmp_path, limit=1)
    assert seen["register.csv"] == "invoice_number,total\nA-1,5\nREG-1,7\n"
    assert [x["invoice_number"] for x in out["items"]] == ["A-1", "REG-1"] and all(x["got"] == x["expected"] for x in out["items"])
    assert out["n_clean"] == 0 and out["false_alarms"] == 0  # C-3 (outside --limit) must not count
    run.evaluate_register(Api(), tmp_path, limit=None)
    assert "register.xlsx" in seen

    class Bad(Api):
        def wait(self, i): return {"id": i, "status": "failed", "error_code": "eval_timeout"}

    with pytest.raises(SystemExit, match="eval_timeout"):
        run.evaluate_register(Bad(), tmp_path, limit=1)


def test_check_config_refuses_missing_or_empty_keys():
    full = {"provider": "local", "extract_send_images": "ocr_pages", "second_reader": "always", "grounding_mode": "on"}
    run.check_config(full, "none", "local", "auto")
    for cfg in ({}, {k: v for k, v in full.items() if k != "grounding_mode"}, {k: v for k, v in full.items() if k != "provider"}, {**full, "provider": ""}, {**full, "second_reader": None}):
        with pytest.raises(SystemExit, match="has no"):
            run.check_config(cfg, "none", "local", "auto")
    with pytest.raises(SystemExit, match="SECOND_READER"):
        run.check_config({**full, "second_reader": "off"}, "none", "local", "auto")
    with pytest.raises(SystemExit, match="OCR"):
        run.check_config(full, "none", "local", "rapidocr")  # unreported engine cannot satisfy an explicit --ocr


def test_dry_run_prices_per_model(tmp_path, capsys):
    generate(tmp_path / "synth", n=30, seed=7)
    run.main(["--dataset", "synth", "--split", "dev", "--dry-run", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    tin, tout = (int(out.split(k + ": ")[1].split()[0]) for k in ("input_tokens", "output_tokens"))
    for model, (pi, po) in {"claude-opus-5-5": (4, 20), "claude-sonnet-5-5": (2, 10), "claude-haiku-5-5": (0.10, 0.50), "claude-fable-5-2": (8, 40)}.items():
        run.main(["--dataset", "synth", "--split", "dev", "--dry-run", "--data-dir", str(tmp_path), "--provider", "claude", "--model", model])
        assert float(capsys.readouterr().out.split("cost_usd: ")[1]) == pytest.approx(tin / 1e6 * pi + tout / 1e6 * po, abs=0.006)


def test_concurrent_evaluate_keeps_sample_order():
    import threading
    import time as _t

    class SlowApi:  # earlier samples finish later, so completion order is the reverse of sample order
        def __init__(self): self.lock, self.active, self.peak = threading.Lock(), 0, 0
        def process(self, s):
            with self.lock:
                self.active += 1; self.peak = max(self.peak, self.active)
            _t.sleep(0.05 * (5 - int(s.id)))
            with self.lock:
                self.active -= 1
            return GOOD
    api, seen = SlowApi(), []
    docs = run.evaluate(api, [sample(i) for i in range(5)], provider="local", on_doc=lambda d: seen.append(len(d)), concurrency=3)
    assert [d["id"] for d in docs] == ["0", "1", "2", "3", "4"] and seen == [1, 2, 3, 4, 5]
    assert api.peak == 3 and [d["cold"] for d in docs] == [True, True, True, False, False]  # the first wave all started on a cold system


def test_duplicate_upload_id_is_never_cleaned_up(tmp_path):
    import httpx
    from eval.client import Api
    deleted = []
    def handler(req):
        if req.method == "POST":
            return httpx.Response(202, json=[{"id": "earlier-file-of-another-user", "duplicate_of": "earlier-file-of-another-user"}])
        deleted.append(req.url.path)
        return httpx.Response(204)
    api = Api(base_url="http://x")
    api.http = httpx.Client(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    p = tmp_path / "a.pdf"; p.write_bytes(b"%PDF")
    api.upload(p)
    assert api.cleanup() == [] and deleted == []


def test_provenance_flags_checkout_vs_live_calibration_mismatch():
    from eval.report import _calibration_mismatch
    assert "MISMATCH" in _calibration_mismatch({"config": {"calibration_fitted": False}, "calibration": {"fitted": True}})
    assert _calibration_mismatch({"config": {"calibration_fitted": True}, "calibration": {"fitted": True}}) == ""


def test_check_config_refuses_unrebuilt_calibration():  # I8: the checkout was fitted but the worker still runs the old file
    cfg = {"provider": "local", "extract_send_images": "ocr_pages", "second_reader": "always", "grounding_mode": "on", "calibration_fitted": False}
    run.check_config(cfg, "none", "local", "auto", {"fitted": False})
    with pytest.raises(SystemExit, match="calibration_fitted=False"):
        run.check_config(cfg, "none", "local", "auto", {"fitted": True})


def test_arm_is_named_from_the_live_config():
    base = dict(run.BASELINE)
    assert run.arm(base) == "baseline" and run.arm(None) == "unverified"
    assert run.arm({**base, "extract_send_images": "always"}) == "extract_send_images=always"
    assert run.arm({**base, "second_reader": "off", "ocr_engine": "paddleocr_vl"}) == "second_reader=off+ocr_engine=paddleocr_vl"


def test_text_only_on_a_text_layer_dataset_is_refused():
    with pytest.raises(SystemExit, match="no-op"):
        run.main(["--dataset", "synth", "--split", "dev", "--ablation", "text_only"])


def test_reader_mismatch_stops_an_explicit_reader_run():
    mixed = {**GOOD, "page_engines": {"paddleocr_vl": 3, "rapidocr": 1}}
    with pytest.raises(SystemExit, match="refusing to label"):
        run.evaluate(FakeApi([mixed]), [sample()], provider="local", reader="paddleocr_vl")
    (d,) = run.evaluate(FakeApi([mixed]), [sample()], provider="local")  # auto: recorded, the report flags it
    assert d["page_engines"] == {"paddleocr_vl": 3, "rapidocr": 1}
    (d,) = run.evaluate(FakeApi([{**GOOD, "page_engines": {"paddleocr_vl": 2}}]), [sample()], provider="local", reader="paddleocr_vl")


def test_page_engines_from_the_api():
    from eval.client import page_engines
    assert page_engines({}, [{"pages": [{"page_no": 1, "width": 1, "height": 1}]}]) is None  # today's PageRef: unverifiable
    assert page_engines({}, [{"pages": [{"page_no": 1, "source": "text_layer", "engine": None}, {"page_no": 2, "source": "ocr", "engine": "rapidocr"}]}]) == {"rapidocr": 1}
    assert page_engines({"pages": [{"engine": "paddleocr_vl"}]}, []) == {"paddleocr_vl": 1}


def test_evidence_is_kept_in_the_result():
    inv = {**GOOD["invoices"][0], "meta": {"total": {"confidence": 0.2, "signals": {}, "rejected": {"value": "99", "reason": "not_visible"}, "notes": ["n"]}},
           "issues": [{"code": "suspicious_content"}], "line_items": [{**TRUTH["line_items"][0], "meta": {"notes": ["line_amount_mismatch"]}}]}
    res = {**GOOD, "file_id": "f1", "documents": [{"page_from": 1, "page_to": 1}], "stages": [{"stage": "extract", "duration_ms": 5}], "invoices": [inv, {**inv, "id": "second"}]}
    (d,) = run.evaluate(FakeApi([res]), [sample()], provider="local")
    ev = d["evidence"]
    assert ev["file_id"] == "f1" and ev["stages"][0]["stage"] == "extract" and len(ev["invoices"]) == 2
    assert ev["invoices"][0]["meta"]["total"]["rejected"]["value"] == "99" and ev["invoices"][0]["line_items"][0]["meta"]["notes"] == ["line_amount_mismatch"]
    assert d["issues"] == [{"code": "suspicious_content"}]


def test_flat_keeps_the_whole_field_meta():
    from eval.client import _flat
    f = _flat({"id": "i", "total": "5", "field_meta": {"total": {"confidence": 0.5, "signals": {"a": 1}, "rejected": {"value": "6"}, "notes": ["x"]}},
               "line_items": [{"description": "Pen", "amount": "5", "meta": {"notes": ["y"]}}], "document": {"page_from": 2, "page_to": 3}, "pages": [{"page_no": 2}]})
    assert f["meta"]["total"]["rejected"] == {"value": "6"} and f["meta"]["total"]["notes"] == ["x"] and f["line_items"][0]["meta"] == {"notes": ["y"]}
    assert (f["page_from"], f["page_to"], f["pages"]) == (2, 3, [{"page_no": 2}])


class StackApi:
    """Enough of client.Api for run.main: no network."""
    def __init__(self, live=(), cfg=None):
        self.live, self.cfg, self.uploaded, self.cleaned = list(live), cfg or {**run.BASELINE, "calibration_fitted": False}, [], False
    def login(self): pass
    def config(self): return self.cfg
    def system_info(self): return {}
    def files(self): return iter(self.live)
    def process(self, s):
        self.uploaded.append(f"id-{s.id}")
        return {**GOOD, "file_id": f"id-{s.id}"}
    def cleanup(self):
        self.cleaned = True
        return []


def _main(monkeypatch, tmp_path, api, *extra):
    import eval.client
    if not (tmp_path / "data" / "synth").is_dir():  # regenerating changes the PDF bytes (WeasyPrint timestamps)
        generate(tmp_path / "data" / "synth", n=30, seed=7)
    monkeypatch.setattr(eval.client, "Api", lambda: api)
    monkeypatch.setattr(run, "_calibration", lambda: {"fitted": False})
    run.main(["--dataset", "synth", "--split", "dev", "--limit", "2", "--data-dir", str(tmp_path / "data"), "--out-dir", str(tmp_path / "out"), "--concurrency", "1", *extra])
    (out,) = (tmp_path / "out").glob("*.json")
    return json.loads(out.read_text())


def test_keep_files_records_ids_and_skips_cleanup(monkeypatch, tmp_path):
    api = StackApi()
    r = _main(monkeypatch, tmp_path, api, "--keep-files")
    assert not api.cleaned and r["kept_file_ids"] == api.uploaded and len(r["kept_file_ids"]) == 2
    assert r["arm"] == "baseline" and "-baseline-" in r["run_id"] and r["complete"]


def test_preflight_aborts_on_a_possible_collision_before_uploading(monkeypatch, tmp_path):
    generate(tmp_path / "data" / "synth", n=30, seed=7)
    from eval.datasets import load
    size = load("synth", "dev", 1, tmp_path / "data")[0].files[0].stat().st_size
    api = StackApi(live=[{"id": "theirs", "original_name": "clean.pdf", "size_bytes": size}, {"id": "other", "size_bytes": 1}])
    with pytest.raises(SystemExit, match="theirs") as e:
        _main(monkeypatch, tmp_path, api)
    assert "other" not in str(e.value) and api.uploaded == []
    with pytest.raises(SystemExit, match="--fresh"):
        _main(monkeypatch, tmp_path, StackApi(live=[{"id": "other", "size_bytes": 1}]), "--fresh")


def test_preflight_uses_sha256_when_the_api_has_it(tmp_path):
    p = tmp_path / "a.pdf"; p.write_bytes(b"%PDF-1")
    import hashlib
    same_size_other_bytes = {"id": "x", "size_bytes": 6, "sha256": "0" * 64}
    run.preflight(StackApi(live=[same_size_other_bytes]), [p], fresh=False)
    with pytest.raises(SystemExit, match="sha256"):
        run.preflight(StackApi(live=[{**same_size_other_bytes, "sha256": hashlib.sha256(b"%PDF-1").hexdigest()}]), [p], fresh=False)


def test_check_switch_needs_the_value_and_a_fresh_settings_row():
    cfg = {"second_reader": "off", "worker_settings_updated_at": "2026-12-13T10:00:05.1+00:00"}
    assert run.check_switch(cfg, "second_reader", "off", "2026-12-13T10:00:00.123456789Z") is True
    assert run.check_switch(cfg, "second_reader", "off") is False  # worker start unreadable: value check only
    with pytest.raises(SystemExit, match="expected off"):
        run.check_switch({**cfg, "second_reader": "always"}, "second_reader", "off")
    with pytest.raises(SystemExit, match="stale"):
        run.check_switch({**cfg, "worker_settings_updated_at": "2026-12-13T09:59:00+00:00"}, "second_reader", "off", "2026-12-13T10:00:00.5Z")
    with pytest.raises(SystemExit, match="worker_settings_updated_at"):  # an older core without the field (CE1) is a clear refusal
        run.check_switch({"second_reader": "off"}, "second_reader", "off", "2026-12-13T10:00:00Z")


def test_wait_raises_on_http_errors_and_relogs_on_401():
    import httpx
    from eval.client import Api
    calls = []
    def handler(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(200, json={})
        if len([c for c in calls if c.endswith("/files/a")]) == 1:
            return httpx.Response(401, json={"code": "unauthenticated"})
        return httpx.Response(500 if req.url.path.endswith("/files/b") else 200, json={"status": "completed"})
    api = Api(base_url="http://x", email="e", password="p")
    api.http = httpx.Client(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    assert api.wait("a")["status"] == "completed" and any(c.endswith("/auth/login") for c in calls)
    with pytest.raises(httpx.HTTPStatusError):
        api.wait("b")


def test_invoices_are_paged_and_in_document_order():
    import httpx
    from eval.client import Api
    ids = [f"i{n}" for n in range(130)]
    def handler(req):
        if req.url.path.endswith("/invoices"):
            off = int(req.url.params["offset"])
            return httpx.Response(200, json={"items": [{"id": i} for i in ids[off:off + 100]], "total": len(ids)})
        i = req.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={"id": i, "document": {"page_from": 200 - ids.index(i), "page_to": 200 - ids.index(i)}})
    api = Api(base_url="http://x")
    api.http = httpx.Client(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    got = api.invoices("f")
    assert len(got) == 130 and [g["page_from"] for g in got] == sorted(g["page_from"] for g in got)


def test_calibrate_reads_only_complete_baseline_dev_runs_of_the_current_version(tmp_path):
    fake_result(tmp_path / "a.json")
    fake_result(tmp_path / "b.json", complete=False)
    fake_result(tmp_path / "c.json", config={**CFG, "second_reader": "off"})  # an ablation stored as --ablation none would still be caught
    fake_result(tmp_path / "d.json", config={**CFG, "extract_send_images": "always"}, label="text_image")
    fake_result(tmp_path / "e.json", config={**CFG, "build_id": "b0"}, started_at="2026-12-01T00:00:00+00:00")
    fake_result(tmp_path / "f.json", config_checked=False, config=None)
    fake_result(tmp_path / "g.json", outcomes=(GOOD, {**GOOD, "duplicate_of": "x"}))
    fake_result(tmp_path / "h.json", config={k: v for k, v in CFG.items() if k != "build_id"}, started_at="2026-12-01T00:00:00+00:00")
    ok, skipped = calibrate.select(tmp_path)
    assert [r["_file"] for r in ok] == ["a.json"] and len(skipped) == 7
    assert any("e.json: another pipeline build (b0)" in x for x in skipped) and any("d.json: not the baseline arm (extract_send_images=always)" in x for x in skipped)
    assert any("g.json: 1 duplicate document" in x for x in skipped) and any("h.json: no config.build_id" in x for x in skipped)


def test_calibrate_refuses_when_no_result_has_a_build_id(tmp_path):
    fake_result(tmp_path / "a.json", config={k: v for k, v in CFG.items() if k != "build_id"})
    with pytest.raises(SystemExit, match="build_id"):
        calibrate.main(["--results", str(tmp_path), "--out", str(tmp_path / "c.json")])


def test_calibrate_cv_groups_by_sample_id_across_runs(tmp_path):  # synth and synth_scan share sample ids: one id must never be on both sides
    docs = [_signal_doc(1, True)] * 5 + [_signal_doc(0, False)] * 3
    fake_result(tmp_path / "a.json", outcomes=docs)
    fake_result(tmp_path / "b.json", "synth_scan", outcomes=docs)
    _rewrite(tmp_path / "b.json", lambda r: r.update(split="dev"))
    ok, _ = calibrate.select(tmp_path)
    groups = [g for *_, g in calibrate.rows(ok)]
    assert len(ok) == 2 and len(set(groups)) == 8


def test_calibrate_cv_needs_enough_documents(tmp_path):
    fake_result(tmp_path / "a.json", outcomes=[_signal_doc(1, True), _signal_doc(0, False)])
    with pytest.raises(SystemExit, match="2 documents.*--cv 5"):
        calibrate.main(["--results", str(tmp_path), "--out", str(tmp_path / "c.json"), "--cv", "5"])


def _signal_doc(ge, correct):
    sig = {"grounded_exact": ge, "source_text_layer": 0, "ocr_conf": 0.7}
    f = {"invoice_number": "inv 1" if correct else "WRONG"}
    return {**GOOD, "invoices": [{**GOOD["invoices"][0], "fields": f, "meta": {"invoice_number": {"confidence": 0.5, "signals": sig}}}]}


def test_calibrate_refuses_sign_inverted_coefficients(tmp_path):
    fake_result(tmp_path / "a.json", outcomes=[_signal_doc(1, False)] * 8 + [_signal_doc(0, True)] * 8)
    out = tmp_path / "calibration.json"
    with pytest.raises(SystemExit, match="sign-inverted.*grounded_exact"):
        calibrate.main(["--results", str(tmp_path), "--out", str(out)])
    assert not out.exists()


def test_calibrate_cross_validated_fit_and_ocr_neutral(tmp_path, capsys):
    fake_result(tmp_path / "a.json", outcomes=[_signal_doc(1, True)] * 7 + [_signal_doc(1, False)] * 2 + [_signal_doc(0, False)] * 6 + [_signal_doc(0, True)])
    out = tmp_path / "calibration.json"
    calibrate.main(["--results", str(tmp_path), "--out", str(out), "--cv", "4"])
    c = json.loads(out.read_text())
    assert c["fitted"] and c["grounded_exact"] > 0 and c["ocr_conf_neutral"] == pytest.approx(0.7)
    assert "out-of-fold (4 folds by document" in capsys.readouterr().out


def _rewrite(path, f):
    r = json.loads(path.read_text())
    f(r)
    path.write_text(json.dumps(r))


def test_report_states_live_calibration_fitted(tmp_path):
    fake_result(tmp_path / "a.json", config={**CFG, "calibration_fitted": False})
    md = render_report(tmp_path)
    assert "calibration_fitted=False (live /config)" in md and "MISMATCH" in md
    fake_result(tmp_path / "a.json", config={k: v for k, v in CFG.items() if k != "calibration_fitted"})
    assert "calibration_fitted not reported by /config" in render_report(tmp_path)


def test_report_line_items_strict_with_columns_and_flags_legacy(tmp_path):
    fake_result(tmp_path / "a.json")
    md = render_report(tmp_path)
    assert "every scored cell" in md and "| unit_price |" in md
    _rewrite(tmp_path / "a.json", lambda r: [d["line_items"].pop("scorer") for d in r["documents"]])
    assert "LEGACY line-item score" in render_report(tmp_path)


def test_report_reader_is_verified_from_page_engines(tmp_path):
    fake_result(tmp_path / "a.json")
    assert "not verified per page" in render_report(tmp_path)
    _rewrite(tmp_path / "a.json", lambda r: [d.update(page_engines={"rapidocr": 2}) for d in r["documents"]])
    assert "rapidocr (verified on 6 OCR pages)" in render_report(tmp_path)
    _rewrite(tmp_path / "a.json", lambda r: r["documents"][0].update(page_engines={"paddleocr_vl": 1}))
    assert "READER MISMATCH" in render_report(tmp_path)


def test_report_names_the_arm_and_the_text_layer_no_image_case(tmp_path):
    fake_result(tmp_path / "a.json", arm="baseline")
    md = render_report(tmp_path)
    assert "arm baseline" in md and "text-layer pages send no image" in md
    fake_result(tmp_path / "a.json", arm="extract_send_images=always", config={**CFG, "extract_send_images": "always"})
    assert "arm extract_send_images=always" in render_report(tmp_path)


def test_report_separates_latency_from_throughput(tmp_path):
    fake_result(tmp_path / "a.json", concurrency=1, finished_at="2026-12-13T08:01:00+00:00")
    md = render_report(tmp_path)
    assert "unloaded (concurrency 1)" in md and "Throughput" in md
    fake_result(tmp_path / "a.json", concurrency=6)
    assert "includes queueing behind 6 in flight" in render_report(tmp_path)


def test_cloud_baseline_sends_images_so_text_image_is_its_baseline():  # core config: EXTRACT_SEND_IMAGES defaults to always, ocr_pages only for local
    cloud = {**run.BASELINE, "provider": "claude", "extract_send_images": "always"}
    run.check_config(cloud, "none", "claude", "auto")
    assert run.arm(cloud) == "provider=claude"
    with pytest.raises(SystemExit, match="no-op"):
        run.check_config(cloud, "text_image", "claude", "auto")
    assert run.arm({**cloud, "extract_send_images": "ocr_pages"}) == "provider=claude+extract_send_images=ocr_pages"


def test_report_flags_every_legacy_line_item_figure(tmp_path):
    fake_result(tmp_path / "a.json")
    _rewrite(tmp_path / "a.json", lambda r: [d["line_items"].pop("scorer") for d in r["documents"]])
    md = render_report(tmp_path)
    assert "every scored cell is right" not in md
    assert md.count("legacy") >= 2 and "All fields correct (95% CI), LEGACY" in md


def test_streams_and_register_abort_on_a_duplicate_upload(tmp_path):
    (tmp_path / "synth" / "streams").mkdir(parents=True)
    (tmp_path / "synth" / "streams" / "boundaries.json").write_text(json.dumps({"s.pdf": [{"page_from": 1}]}))

    class Dup:
        def process_file(self, p): return {"status": "completed", "error_code": None, "duplicate_of": "earlier", "documents": []}
        def upload(self, p): return {"id": "earlier", "duplicate_of": "earlier"}
    with pytest.raises(SystemExit, match="duplicate"):
        run.evaluate_streams(Dup(), tmp_path)
    with pytest.raises(SystemExit, match="duplicate"):
        run._uploaded(Dup(), tmp_path / "x.csv", "register")


def _api(handler):
    import httpx
    from eval.client import Api
    api = Api(base_url="http://x", email="e", password="p")
    api.http = httpx.Client(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    return api


def test_upload_and_cleanup_relogin_once_on_401(tmp_path):
    import httpx
    seen = {"post": 0, "delete": 0, "login": 0}
    def handler(req):
        if req.url.path.endswith("/auth/login"):
            seen["login"] += 1
            return httpx.Response(200, json={})
        k = "post" if req.method == "POST" else "delete"
        seen[k] += 1
        if seen[k] == 1:
            return httpx.Response(401, json={"code": "unauthenticated"})
        return httpx.Response(202, json=[{"id": "f1"}]) if k == "post" else httpx.Response(204)
    api = _api(handler)
    p = tmp_path / "a.pdf"; p.write_bytes(b"%PDF")
    assert api.upload(p)["id"] == "f1" and api.cleanup() == [] and seen == {"post": 2, "delete": 2, "login": 2}


def test_wall_clock_stops_at_the_terminal_status(monkeypatch, tmp_path):
    import httpx
    from eval import client
    import time as real_time
    from types import SimpleNamespace
    clock = iter([0.0, 2.0, 5.0])  # upload start, terminal status seen, read-back done
    monkeypatch.setattr(client, "time", SimpleNamespace(perf_counter=lambda: next(clock), monotonic=real_time.monotonic, sleep=real_time.sleep))
    def handler(req):
        if req.method == "POST":
            return httpx.Response(202, json=[{"id": "f1"}])
        if req.url.path.endswith("/files/f1"):
            return httpx.Response(200, json={"id": "f1", "status": "failed", "error_code": "x"})
        return httpx.Response(200, json={"items": []})
    p = tmp_path / "a.pdf"; p.write_bytes(b"%PDF")
    res = _api(handler).process_file(p)
    assert (res["wall_s"], res["readback_s"]) == (2.0, 3.0)
    (d,) = run.evaluate(FakeApi([{**GOOD, "wall_s": 2.0, "readback_s": 3.0}]), [sample()], provider="local")
    assert (d["wall_s"], d["readback_s"]) == (2.0, 3.0)


def test_report_links_method_and_has_summary_slot(tmp_path):
    (tmp_path / "r").mkdir()
    md = render_report(tmp_path / "r")
    assert "METHOD.md" in md and "HARDWARE.md" in md
    import json
    (tmp_path / "r" / "a.json").write_text(json.dumps({"run_id": "x", "dataset": "synth", "split": "dev", "documents": []}))
    assert "<!-- EVAL: plain-language summary" in render_report(tmp_path / "r")
    s = tmp_path / "S.md"
    s.write_text("Plain words.")
    out = render_report(tmp_path / "r", s)
    assert "Plain words." in out and "<!-- EVAL: plain" not in out


def test_reconcile_maps_the_contract_item_shape_to_invoice_numbers():
    """Contracts section 8: items carry left_id/right_id, never an invoice number. The client must resolve the ids through
    each file's invoice list; the first final register run scored 0 of 24 because every number came back None."""
    import httpx
    from eval.client import Api
    invs = {"L": [{"id": "l1", "invoice_number": "A-1"}, {"id": "l2", "invoice_number": "REG-1"}], "R": [{"id": "r1", "invoice_number": "A-1"}, {"id": "r2", "invoice_number": "B-2"}]}
    def handler(req):
        p = req.url.path
        if req.method == "POST" and p.endswith("/reconciliations"):
            return httpx.Response(201, json={"id": "rec"})
        if p.endswith("/reconciliations/rec"):
            return httpx.Response(200, json={"id": "rec", "summary": {}, "items": [
                {"left_id": "l1", "right_id": "r1", "outcome": "mismatch", "diffs": {"total": ["5.00", "6.00"]}, "notes": []},
                {"left_id": "l2", "right_id": None, "outcome": "missing_right", "diffs": {}, "notes": []},
                {"left_id": None, "right_id": "r2", "outcome": "missing_left", "diffs": {}, "notes": []}]})
        if p.endswith("/invoices"):
            return httpx.Response(200, json={"items": invs[req.url.params["file_id"]][int(req.url.params["offset"]):], "total": 2})
        return httpx.Response(404)
    api = Api(base_url="http://x")
    api.http = httpx.Client(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    got = api.reconcile("L", "R")
    assert [(g["invoice_number"], g["outcome"]) for g in got] == [("A-1", "mismatch"), ("REG-1", "missing_right"), ("B-2", "missing_left")]
    assert got[0]["left_number"] == "A-1" and got[0]["right_number"] == "A-1" and got[0]["diffs"] == {"total": ["5.00", "6.00"]}


def test_register_result_keeps_the_raw_reconciliation_items(tmp_path):
    base = tmp_path / "synth"
    from pypdf import PdfWriter
    d = base / "0000"
    d.mkdir(parents=True)
    w = PdfWriter(); w.add_blank_page(10, 10); w.write(d / "clean.pdf")
    (d / "truth.json").write_text(json.dumps({"invoice_number": "A-1", "split": "test"}))
    (base / "register_test.xlsx").write_bytes(b"x")
    (base / "register_test_mismatches.json").write_text(json.dumps([{"kind": "total_changed", "invoice_number": "A-1", "sample": "0000"}]))
    raw = [{"invoice_number": "A-1", "left_number": "A-1", "right_number": "A-1", "outcome": "mismatch", "diffs": {"total": ["5.00", "6.00"]}, "notes": []}]

    class Api:
        def upload(self, p): return {"id": p.name}
        def wait(self, i): return {"id": i, "status": "completed"}
        def reconcile(self, l, r): return raw

    out = run.evaluate_register(Api(), tmp_path, limit=None, split="test")
    assert out["reconciliation_items"] == raw and out["items"][0]["got"] == "mismatch"


def _dup_doc(i, file_id, dup_of=None, truth="X", pred="X"):
    st = "duplicate" if dup_of else "completed"
    return {"id": i, "status": st, "error_code": "duplicate_of" if dup_of else None, "duplicate_of": dup_of, "pages": 1, "wall_s": 1.0, "server_s": 1.0, "cold": False,
            "n_invoices": 0 if dup_of else 1, "fields": {"total": {"truth": truth, "pred": None if dup_of else pred, "outcome": "missed" if dup_of else ("correct" if truth == pred else "wrong"), "confidence": None if dup_of else 0.9, "signals": {}}},
            "line_items": None, "issues": [], "needs_review": None if dup_of else True, "usage": {}, "evidence": {"file_id": None if dup_of else file_id, "invoices": []}}


def test_in_run_dataset_duplicates_are_scored_with_the_original_prediction():
    """SROIE test holds byte-identical images (0009/0012 ...): the second upload comes back duplicate_of the FIRST upload of
    the same run. That is a dataset duplicate, not a stale stack: score the copy with the original's prediction against the
    copy's own truth, keep it out of the timings, and do not stamp the run INVALID. A duplicate of a file outside the run stays INVALID."""
    from eval.metrics import resolve_in_run_duplicates, summarize
    docs = [_dup_doc("a", "f1"), _dup_doc("b", None, dup_of="f1"), _dup_doc("c", None, dup_of="elsewhere")]
    out = resolve_in_run_duplicates(docs)
    assert out[1]["status"] == "completed" and out[1]["in_run_duplicate_of"] == "a" and out[1]["fields"]["total"]["pred"] == "X" and out[1]["fields"]["total"]["outcome"] == "correct"
    assert out[1]["wall_s"] is None and out[1]["needs_review"] is True
    assert out[2]["status"] == "duplicate"  # not in this run: stays a failure
    s = summarize(out)
    assert s["n_duplicates"] == 1 and s["n_in_run_duplicates"] == 1 and s["time_s"]["per_document_warm"]["n"] == 1
    other = resolve_in_run_duplicates([_dup_doc("a", "f1"), _dup_doc("b", None, dup_of="f1", truth="Y")])
    assert other[1]["fields"]["total"]["outcome"] == "wrong"  # re-scored against the copy's own truth, never copied


def test_report_does_not_mark_in_run_duplicates_invalid(tmp_path):
    r = {"run_id": "sroie-x", "dataset": "sroie", "split": "test", "complete": True, "documents": [_dup_doc("a", "f1"), _dup_doc("b", None, dup_of="f1")]}
    (tmp_path / "r.json").write_text(json.dumps(r))
    md = render_report(tmp_path)
    assert "INVALID" not in md and "1 byte-identical copies in the dataset" in md


def test_report_scale_memory_only_when_sampled_on_the_run_host(tmp_path):
    base = {"dataset": "scale", "split": "scale", "kind": "scale", "complete": True}
    (tmp_path / "a.json").write_text(json.dumps({**base, "run_id": "legacy", "scale": {"peak_memory_mib": {"other-worker-1": 5.0}}}))
    (tmp_path / "b.json").write_text(json.dumps({**base, "run_id": "local", "scale": {"peak_memory_mib": {"docintel-worker-1": 7.0}, "peak_memory_host": "localhost"}}))
    md = render_report(tmp_path)
    assert "other-worker-1" not in md and "not measured on the run host" in md and "docintel-worker-1 7 MiB" in md


def test_mem_sampler_reads_only_a_local_stack_and_its_own_containers(monkeypatch):
    from eval import scale
    assert scale.sampler_host("https://localhost:8443") == "localhost" and scale.sampler_host("https://192.0.2.10:8643") is None
    out = "docintel-worker-1\t500MiB / 1GiB\ndocintel-dgx-worker-1\t9GiB / 1GiB\nother-project_worker_x-1\t9MiB / 1GiB\ndocintel-ocr-1\t1GiB / 2GiB\n"
    monkeypatch.setattr(scale.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": out})())
    m = scale.MemSampler(project="docintel")
    m.stop_ev.set()
    m.sample()
    assert m.peak == {"docintel-worker-1": 500.0, "docintel-ocr-1": 1024.0}


def test_diagnose_cause_separates_refusals_of_right_and_wrong_values():
    from eval.diagnose import cause
    inv = {"meta": {"total": {"rejected": {"value": "60.0", "reason": "not_in_evidence"}}, "tax": {"rejected": {"value": "5", "reason": "not_in_evidence"}}}}
    assert cause("total", {"outcome": "missed", "truth": "60000"}, inv) == "missed: grounding refused a wrong value 1000x too small (not_in_evidence)"
    assert cause("tax", {"outcome": "missed", "truth": "5.00"}, inv) == "missed: grounding refused a CORRECT value (not_in_evidence)"
    assert cause("subtotal", {"outcome": "missed", "truth": "1"}, inv) == "missed: model returned null"
    assert cause("total", {"outcome": "missed", "truth": "1"}, None) == "missed: no invoice"


def test_report_labels_a_harness_fix_rerun_and_lists_superseded_files(tmp_path):
    r = {"run_id": "register-x-harnessfix", "dataset": "register", "split": "test", "kind": "register", "label": "final-4090-harnessfix", "complete": True,
         "config": {"build_id": "b2"}, "items": [{"invoice_number": "A-1", "kind": "total_changed", "expected": "mismatch", "got": "mismatch"}], "n_clean": 1, "false_alarms": 0}
    (tmp_path / "r.json").write_text(json.dumps(r))
    (tmp_path / "superseded").mkdir()
    (tmp_path / "superseded" / "old.json").write_text(json.dumps({**r, "run_id": "register-old", "label": "final-4090"}))
    md = render_report(tmp_path)
    assert "Re-run after a harness fix (pipeline unchanged)" in md and "register-old" in md and "1 of 1" in md


def test_run_info_is_recorded_in_the_result(monkeypatch, tmp_path):
    r = _main(monkeypatch, tmp_path, StackApi(), "--run-info", "host=DGX 1 via Cloudflare", "--run-info", "llm_rpm=120")
    assert r["run_info"] == {"host": "DGX 1 via Cloudflare", "llm_rpm": "120"}
    assert _main(monkeypatch, tmp_path / "b", StackApi())["run_info"] == {}
    with pytest.raises(SystemExit, match="KEY=VALUE"):
        _main(monkeypatch, tmp_path / "c", StackApi(), "--run-info", "nokey")


def test_report_names_model_and_public_host_and_keeps_private_hosts_out(tmp_path):
    """Runs side by side: the published run (no run_info, host from the label), a 9B pool run, a Qwen4 run on one DGX behind an
    owner-hosted endpoint and a subset retry. Model and Host / pool are columns; host names, paths and endpoints never reach the report."""
    private = "--data-dir /home/someone/data --out-dir '~/x/results' --run-info 'host=DGX 1 via Cloudflare (https://llm.example.org); private-host-xyz'"
    fake_result(tmp_path / "a.json", label="final-4090")
    fake_result(tmp_path / "b.json", label="dgx-9b-pool2", config={**CFG, "models": {"extract": "Qwen/Qwen3.5-9B"}, "llm_concurrency": 24}, concurrency=24,
                command=f"python -m eval.run {private}", run_info={"host": "9b-pool http://9b-pool:8000 (private-host-xyz)", "pool_members_healthy_at_start": "DGX Spark (GB10):0.34.0 DGX Spark (GB10):0.35.0", "llm_rpm": "120"})
    fake_result(tmp_path / "c.json", label="dgx-q4", config={**CFG, "models": {"extract": "qwen4-35b-a3b"}}, command=f"python -m eval.run {private}",
                run_info={"host": "DGX Spark (GB10) via Cloudflare (https://llm.example.org)", "llm_rpm": "120"})
    fake_result(tmp_path / "d.json", label="dgx-q4-retry", config={**CFG, "models": {"extract": "qwen4-35b-a3b"}},
                run_info={"host": "q4-pool (http://q4-pool:8000): private-host-xyz", "pool_members": "DGX Spark (GB10),DGX Spark (GB10)", "healthy_members_at_start": "DGX Spark (GB10)"})
    fake_result(tmp_path / "e.json", label="final")
    md = render_report(tmp_path)
    assert "not recorded in the result file (see HARDWARE.md)" in md
    assert "| Run | Model | Hardware | build_id |" in md and "NVIDIA RTX 4090 (from the run label" in md and "LLM_RPM not recorded (default 50)" in md
    assert "| b | Qwen/Qwen3.5-9B | DGX Spark (GB10) |" in md and "| c | qwen4-35b-a3b | DGX Spark (GB10) |" in md and "24 / 24, LLM_RPM 120" in md
    assert "| d | qwen4-35b-a3b | DGX Spark (GB10) |" in md
    assert "a subset, not a full run" in md and "document pipeline on the x86 host's CPU" in md
    table_rows = [line for line in md.splitlines() if line.startswith(("| a |", "| b |", "| c |"))]
    assert [row.split(" | ")[0] for row in table_rows][:3] == ["| a", "| b", "| c"]  # published first, then 9B on DGX, then Qwen4
    for leak in ("/home/", "~/x", "private-host-xyz", "llm.example.org", "9b-pool:8000", "q4-pool:8000", "Cloudflare", "DGX Spark #"):
        assert leak not in md, leak


def test_published_report_has_no_private_strings():
    """The real result files, rendered: no home path, user, private host id or per-machine label, endpoint, LAN address or job directory."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    md = render_report(root / "eval/results", root / "docs/evaluation/SUMMARY.md")
    private = r"/home/|\.claude/jobs|llm\.[a-z]+\.com|\b(?:10\.\d+|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d+\.\d+|\bRL21|aitopatom|\b(?:dgx[1-5]|b3f3|7b29)\b|\bDGX [1-5]\b|DGX Spark #|\bsk-"
    assert not re.findall(private, md, re.I)
    # the raw files too: where a run was served is recorded as the hardware class, never as machines, tunnels or endpoints
    setup = r"Cloudflare|tunnel|driver|removed|listed|:8000|relay|least_conn|ssh"
    for f in (root / "eval/results").rglob("*.json"):
        r = json.loads(f.read_text())
        for v in [r.get("command") or "", *(r.get("run_info") or {}).values()]:
            assert not re.search(private, v, re.I) and not re.search(setup, v, re.I), (f.name, v)
        for v in (r.get("run_info") or {}).values():
            assert v.count("GB10") <= 1, (f.name, v)  # one hardware class, never a list of machines
