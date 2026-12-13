import json

import pytest
from PIL import Image

from eval.datasets import cord, load, sroie
from eval.datasets.synth import FIELDS
from eval.metrics import classify

GT = {"menu": [{"nm": "NASI", "cnt": "2", "unitprice": "10.000", "price": "20.000"}, {"nm": "TEH", "price": "4,000", "sub": {"nm": "ICE", "price": "1,000"}}],
      "sub_total": {"subtotal_price": "25.000", "tax_price": "2.500"}, "total": {"total_price": "27.500", "cashprice": "30.000"}}


def test_cord_mapping():
    t = cord.map_truth(GT)
    assert t["subtotal"] == "25000" and t["tax"] == "2500" and t["total"] == "27500"
    assert t["line_items"][0] == {"description": "NASI", "quantity": "2", "unit_price": "10000", "amount": "20000"}
    assert [r["description"] for r in t["line_items"]] == ["NASI", "TEH", "ICE"] and t["line_items"][1]["amount"] == "4000"
    assert classify("total", t["total"], "27500") == "correct"
    assert cord.map_truth({"menu": {"nm": "X", "price": "5"}, "total": {"total_price": "5"}}) == {"line_items": [{"description": "X", "quantity": None, "unit_price": None, "amount": "5"}], "subtotal": None, "tax": None, "total": "5"}


def test_cord_load_writes_images_under_data_dir(tmp_path):
    recs = [{"image": Image.new("RGB", (4, 4)), "ground_truth": json.dumps({"gt_parse": GT})}] * 3
    s = cord.load("test", 2, tmp_path, records=recs)
    assert len(s) == 2 and s[0].files[0].is_file() and tmp_path in s[0].files[0].parents and s[0].scored_fields == ["subtotal", "tax", "total", "line_items"]


@pytest.mark.parametrize("raw,iso", [("15/01/2019", "2019-01-15"), ("2018-03-15", "2018-03-15"), ("5 JAN 2019", "2019-01-05"), ("15-01-19", "2019-01-15"), ("4/22/2018", "2018-04-22"), ("garbage", "garbage"), ("", None)])
def test_sroie_dates(raw, iso):
    assert sroie.to_iso(raw) == iso


def test_sroie_mapping_and_load(tmp_path):
    ent = {"company": "OJC MARKETING SDN BHD", "date": "15/01/2019", "address": "x", "total": "193.00"}
    assert sroie.map_truth(ent) == {"supplier_name": "OJC MARKETING SDN BHD", "invoice_date": "2019-01-15", "total": "193.00"}
    s = sroie.load("test", None, tmp_path, records=[{"image": Image.new("RGB", (4, 4)), "objects": {"entities": ent}}])
    assert s[0].scored_fields == ["supplier_name", "invoice_date", "total"]


def test_synth_loader(tmp_path):
    for i, (split, pages) in enumerate([("dev", 1), ("test", 2), ("test", 1)]):
        d = tmp_path / "synth" / f"{i:04d}"
        d.mkdir(parents=True)
        (d / "truth.json").write_text(json.dumps({"split": split, "pages": pages, "invoice_number": "A", "line_items": []}))
        (d / "clean.pdf").write_bytes(b"%PDF")
        for n, name in enumerate(["scan.png", "scan_2.png", "scan_10.png"][:pages + (i == 1)]):
            (d / name).write_bytes(b"x")
    assert [s.id for s in load("synth", "test", None, tmp_path)] == ["0001", "0002"]
    sc = load("synth_scan", "test", 1, tmp_path)
    assert len(sc) == 1 and [p.name for p in sc[0].files] == ["scan.png", "scan_2.png", "scan_10.png"][:len(sc[0].files)] and sc[0].scored_fields == FIELDS
