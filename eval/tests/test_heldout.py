import csv, hashlib, json

import pytest
from pypdf import PdfReader

from eval import run
from eval.synth.generate import generate, generate_heldout


def truths(root):
    return [json.loads(p.read_text()) for p in sorted(root.glob("[0-9][0-9][0-9][0-9]/truth.json"))]


def digest(root, name):
    h = hashlib.sha256()
    for p in sorted(root.glob(f"[0-9][0-9][0-9][0-9]/{name}")):
        h.update(p.read_bytes())
    return h.hexdigest()

EXPECT = {"total_changed": "mismatch", "row_removed": "missing_left", "row_added": "missing_right"}


@pytest.fixture(scope="module")
def root(tmp_path_factory):
    r = tmp_path_factory.mktemp("held") / "synth"  # run.py reads <data-dir>/synth
    generate(r, n=20, seed=7)  # templates cycle t01..t18: ids 12-17 are test split
    return r


@pytest.fixture(scope="module")
def held(root):
    before = {n: digest(root, n) for n in ("clean.pdf", "truth.json", "scan.png")}
    ids = generate_heldout(root, seed=7)["ids"]
    assert before == {n: digest(root, n) for n in before}  # the per-invoice files are untouched
    return ids


def test_heldout_streams_and_register_hold_only_test_ids(root, held):
    test_ids = {f"{i:04d}" for i, t in enumerate(truths(root)) if t["split"] == "test"}
    assert test_ids and {f"{i:04d}" for i in held} == test_ids
    b = json.loads((root / "streams_test" / "boundaries.json").read_text())
    used = [s["invoice"] for segs in b.values() for s in segs]
    assert sorted(used) == sorted(test_ids)  # each test invoice exactly once
    for name, segs in b.items():
        assert len(segs) >= 2 and segs[-1]["page_to"] == len(PdfReader(root / "streams_test" / name).pages)
    mm = json.loads((root / "register_test_mismatches.json").read_text())
    assert {m["kind"] for m in mm} == set(EXPECT) and all(m["sample"] in test_ids for m in mm if m["sample"])
    rows = list(csv.DictReader((root / "register_test.csv").open()))
    by_num = {t["invoice_number"]: f"{i:04d}" for i, t in enumerate(truths(root))}
    assert {by_num[r["invoice_number"]] for r in rows if r["invoice_number"] in by_num} <= test_ids
    assert (root / "register_test.xlsx").exists()


def test_heldout_is_deterministic(root, held):
    names = ["register_test.csv", "register_test_mismatches.json", "streams_test/boundaries.json"]
    first = [(root / n).read_bytes() for n in names]
    assert generate_heldout(root, seed=7)["ids"] == held
    assert first == [(root / n).read_bytes() for n in names]


def test_dev_sets_are_not_the_heldout_ones(root, held):
    assert (root / "streams" / "boundaries.json").read_bytes() != (root / "streams_test" / "boundaries.json").read_bytes()


def test_evaluate_register_test_split_records_ids_and_injected(root, held):
    class Api:
        def upload(self, p): return {"id": p.name}
        def wait(self, i): return {"id": i, "status": "completed"}
        def reconcile(self, l, r):
            mm = json.loads((root / "register_test_mismatches.json").read_text())
            return [{"invoice_number": m["invoice_number"], "outcome": EXPECT[m["kind"]]} for m in mm]
    out = run.evaluate_register(Api(), root.parent, None, "test")
    assert out["invoice_ids"] == sorted(f"{i:04d}" for i in held)
    assert out["n_injected"] == len(out["items"]) and all(x["got"] == x["expected"] for x in out["items"])


def test_evaluate_streams_test_split_records_invoices(root, held):
    class Api:
        def process_file(self, p): return {"status": "completed", "error_code": None, "documents": []}
    out = run.evaluate_streams(Api(), root.parent, "test")
    assert out["invoice_ids"] == sorted(f"{i:04d}" for i in held)
    assert all(s["invoices"] for s in out["streams"])


def test_bad_split_is_refused():
    with pytest.raises(SystemExit):
        run._sfx("val")
