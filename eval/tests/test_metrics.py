import pytest

from eval.metrics import boundary_f1, bootstrap_ci, classify, ece, match_line_items, normalize, parse_money, prf, risk_coverage, summarize
from eval.report import render_report


@pytest.mark.parametrize("truth,pred,outcome", [("INV-1", "inv 1", "correct"), ("INV-1", "INV-2", "wrong"), (None, "INV-2", "hallucinated"), ("INV-1", None, "missed"), (None, None, "correct_null")])
def test_classify_invoice_number(truth, pred, outcome):
    assert classify("invoice_number", truth, pred) == outcome


def test_amounts_and_dates_are_normalized():
    assert classify("total", "1,234.50", "1234.5") == "correct" and classify("invoice_date", "2026-03-04", "2026-03-04") == "correct"
    assert classify("total", "12,50", "12.5") == "correct" and classify("total", "1.234,50", 1234.5) == "correct"
    assert classify("total", "10.00", "10.01") == "wrong" and classify("supplier_name", "ACME, Inc.", "acme  inc") == "correct"


def test_parse_money_dot_thousands_only_when_asked():
    assert parse_money("60.000", dot_thousands=True) == 60000 and parse_money("60.000") == 60
    assert normalize("total", "RM 193.00") == "193"


def test_prf():
    assert prf(["correct"] * 6 + ["wrong", "hallucinated", "missed", "correct_null"]) == pytest.approx({"precision": 0.75, "recall": 0.75, "f1": 0.75, "n": 10, "hallucinated": 1}, abs=1e-9)
    assert prf(["correct_null"])["precision"] is None


def row(d, q, u, a):
    return {"description": d, "quantity": q, "unit_price": u, "amount": a}


TRUTH_3_ROWS = [row("Desk mat", "2", "10.00", "20.00"), row("Office chair", "1", "99.00", "99.00"), row("Printer paper", "5", "3.00", "15.00")]
PRED_2_MATCHING_ROWS = [row("printer paper", "5", "3", "15"), row("Desk Mat", "2.0", "10", "20.00")]


def test_line_items_two_of_three():
    m = match_line_items(TRUTH_3_ROWS, PRED_2_MATCHING_ROWS)
    assert (m["precision"], round(m["recall"], 3)) == (1.0, 0.667)


def test_line_items_below_threshold_is_not_a_match():
    assert match_line_items(TRUTH_3_ROWS[:1], [row("Desk mat", "2", "10.00", "21.00")])["tp"] == 0  # 3 of 4 fields = 0.75


def test_line_item_needs_every_scored_cell():  # C1: wrong quantity / unit price, or refused (null) numbers, are not a row match
    t = [row("Office chair 219", "1", "770.00", "770.00")]
    assert match_line_items(t, [row("Office chair", "219", "1", "770")])["tp"] == 0
    assert match_line_items(t, [row("Office chair 219", None, None, None)])["tp"] == 0
    assert match_line_items(t, [row("Office chair 219", "1", "770", None)])["tp"] == 0
    assert match_line_items(t, [row("Office chair 219", "1.0", "770", "770.0")])["tp"] == 1


def test_null_truth_cell_is_not_scored():  # CORD rows often print no quantity or unit price
    m = match_line_items([row("NASI", None, None, "20000")], [row("NASI", "2", None, "20000")])
    assert m["tp"] == 1 and m["columns"]["quantity"]["n_truth"] == 0 and m["columns"]["amount"] == {"correct": 1, "n_truth": 1, "n_pred": 1}


def test_line_item_columns_are_counted_over_description_aligned_rows():
    t = [row("Desk mat", "2", "10.00", "20.00"), row("Office chair", "1", "99.00", "99.00")]
    p = [row("Desk mat", "20", "1", "20.00"), row("Lamp", "1", "99.00", "99.00")]  # aligned on desc but wrong qty/unit; second row unaligned
    m = match_line_items(t, p)
    assert m["tp"] == 0 and m["scorer"] == 2
    c = m["columns"]
    assert c["description"] == {"correct": 1, "n_truth": 2, "n_pred": 2} and c["amount"] == {"correct": 1, "n_truth": 2, "n_pred": 2}
    assert c["quantity"]["correct"] == 0 and c["unit_price"]["correct"] == 0  # the Lamp row's numbers never count: it is not aligned


def test_assignment_maximises_full_matches_first():
    t = [row("Widget A", "1", "5.00", "5.00"), row("Widget B", "2", "5.00", "10.00")]
    p = [row("Widget B", "1", "5.00", "5.00"), row("Widget A", "1", "5.00", "5.00")]
    assert match_line_items(t, p)["tp"] == 1


def test_summarize_reports_line_item_columns_and_strict_rows():
    li = match_line_items(TRUTH_3_ROWS, [row("Desk mat", "2", "10.00", "20.00"), row("Office chair", "9", "99.00", "99.00")])
    s = summarize([{"status": "completed", "fields": {}, "line_items": li}])
    assert s["line_items"]["recall"] == pytest.approx(1 / 3) and s["line_items"]["scorer"] == 2
    q = s["line_items"]["columns"]["quantity"]
    assert (q["precision"], q["recall"]) == (0.5, pytest.approx(1 / 3))
    legacy = summarize([{"status": "completed", "fields": {}, "line_items": {"tp": 1, "n_truth": 1, "n_pred": 1}}])
    assert legacy["line_items"]["scorer"] == "legacy" and legacy["line_items"]["columns"] is None


def test_numbers_alone_do_not_match_a_line_item():
    assert match_line_items([row("Desk mat", "1", "5.00", "5.00")], [row("Office chair", "1", "5.00", "5.00")])["tp"] == 0
    assert match_line_items([row("Pen", "1", "5.00", "5.00")], [row("Stapler", "1", "5.00", "5.00")])["tp"] == 0
    assert match_line_items([row("Widget A", "1", "5.00", "5.00")], [row("Widgct A", "1", "5.00", "5.00")])["tp"] == 1
    assert match_line_items([row("Widget A", "1", "5.00", "5.00")], [row("Widget A", "1", "5.00", "6.00")])["tp"] == 0  # right text, wrong amount
    t2 = [row("Widget A", "1", "5.00", "5.00"), row("Widget B", "1", "5.00", "5.00")]  # assignment pairs by description when amounts tie
    assert match_line_items(t2, t2[::-1])["tp"] == 2


def test_money_edge_cases():
    assert parse_money("RM.12.50") == 12.5 and parse_money("12.50-") == -12.5 and parse_money("-12.50") == -12.5 and parse_money(".50") == 0.5
    assert normalize("total", "-0.00") == "0" and normalize("total", "0") == "0" and normalize("total", "-0.5") == "-0.5"
    assert classify("total", "10.004", "10.00") == "wrong" and classify("total", "10.0", "10.00") == "correct"


def test_calibration_counts_hallucinations_as_incorrect():
    f = lambda o, c: {"outcome": o, "confidence": c}
    s = summarize([{"status": "completed", "fields": {"a": f("correct", 0.9), "b": f("hallucinated", 0.9)}}])
    assert s["calibration"]["n"] == 2 and s["calibration"]["ece"] == pytest.approx(0.4)


def test_all_fields_correct_needs_ok_status_and_line_items():
    li = lambda tp, nt, npred: {"tp": tp, "n_truth": nt, "n_pred": npred}
    ok = {"a": {"outcome": "correct"}}
    d = lambda status, li_: {"status": status, "fields": ok, "line_items": li_}
    s = summarize([d("completed", li(2, 2, 2)), d("completed", li(1, 2, 2)), d("completed", li(2, 2, 3)), d("failed", li(0, 0, 0)), {"status": "failed", "fields": {"a": {"outcome": "correct_null"}}}])
    assert s["all_fields_correct"] == 0.2


def test_duplicates_are_not_timed_and_counted():
    s = summarize([{"status": "duplicate", "error_code": "duplicate_of", "wall_s": 0.1}, {"status": "completed", "wall_s": 2.0, "cold": False, "server_s": 1.5}])
    assert s["n_duplicates"] == 1 and s["time_s"]["per_document_warm"]["n"] == 1 and s["time_s"]["server_per_document_warm"]["p50"] == 1.5


def test_ece_of_perfect_calibration_is_zero():
    assert ece([1.0] * 5 + [0.0] * 5, [True] * 5 + [False] * 5) == 0.0
    assert ece([0.9] * 10, [True] * 5 + [False] * 5) == pytest.approx(0.4)


def test_risk_coverage():
    assert risk_coverage([0.9, 0.8, 0.1], [True, True, False]) == [(1 / 3, 0.0), (2 / 3, 0.0), (1.0, 1 / 3)]


def test_bootstrap_is_reproducible():
    assert bootstrap_ci([0, 1] * 50, seed=3) == bootstrap_ci([0, 1] * 50, seed=3)
    lo, hi = bootstrap_ci([0, 1] * 50, seed=3)
    assert lo < 0.5 < hi


def test_boundary_f1():
    assert boundary_f1([2, 5, 9], [2, 5, 7])["f1"] == pytest.approx(2 / 3)


def results(ok, failed):
    return [{"id": str(i), "status": "completed", "wall_s": 1.0} for i in range(ok)] + [{"id": f"f{i}", "status": "failed", "error_code": "ocr_timeout"} for i in range(failed)]


def test_failures_stay_in_the_denominator():
    s = summarize(results(ok=8, failed=2))
    assert s["document_success_rate"] == 0.8 and s["n_documents"] == 10 and s["failures"] == {"ocr_timeout": 2}


def test_report_has_no_number_without_a_result_file(tmp_path):
    assert "No results" in render_report(tmp_path / "empty")
