import datetime as dt
import io
import sys

import openpyxl
import pytest
import xlwt
from fastapi.testclient import TestClient

from parser_svc import app as app_mod
from parser_svc.app import create_app
from parser_svc.limits import Limits


def _xlsx(build) -> bytes:
    wb, b = openpyxl.Workbook(), io.BytesIO()
    build(wb)
    wb.save(b)
    return b.getvalue()


def _two_sheets(wb):
    wb.active.title = "Invoices"
    wb.active.append(["a"])
    wb.create_sheet("Lines").append(["b"])


def _types(wb):
    ws = wb.active
    ws.append(["head"])
    ws["A2"], ws["B2"], ws["C2"], ws["D2"], ws["F2"] = "INV-1", dt.date(2026, 3, 4), 1234.5, True, "=1+1"
    ws["F2"].value = "=1+1"


def _cached_formula_xlsx() -> bytes:
    """openpyxl writes no cached values; patch <v>2</v> into the formula cell like Excel would."""
    import zipfile

    src, out = zipfile.ZipFile(io.BytesIO(_xlsx(_types))), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for i in src.infolist():
            d = src.read(i.filename)
            if i.filename == "xl/worksheets/sheet1.xml":
                assert b"<f>1+1</f><v></v>" in d or b"<f>1+1</f><v />" in d or b"<f>1+1</f>" in d
                d = d.replace(b"<f>1+1</f><v></v>", b"<f>1+1</f><v>2</v>").replace(b"<f>1+1</f><v />", b"<f>1+1</f><v>2</v>")
                if b"<v>2</v>" not in d:
                    d = d.replace(b"<f>1+1</f>", b"<f>1+1</f><v>2</v>")
            z.writestr(i, d)
    return out.getvalue()


def _xls() -> bytes:
    wb, b = xlwt.Workbook(), io.BytesIO()
    ws = wb.add_sheet("S")
    ws.write(0, 0, "Invoice")
    ws.write(0, 1, "Total")
    wb.save(b)
    return b.getvalue()


def _500() -> bytes:
    return _xlsx(lambda wb: [wb.active.append([i, f"r{i}"]) for i in range(500)])


def _up(c, raw: bytes) -> str:
    r = c.post("/blobs", content=raw)
    assert r.status_code == 200, r.text
    return r.json()["sha256"]


def rows(c, raw, sheet=0, start=0, end=None):
    p = {"sheet": sheet, "start": start, **({"end": end} if end is not None else {})}
    r = c.post(f"/sheet/{_up(c, raw)}/rows", params=p)
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def test_two_sheets_listed(client):
    sha = _up(client, _xlsx(_two_sheets))
    s = client.get(f"/sheet/{sha}").json()["sheets"]
    assert [x["name"] for x in s] == ["Invoices", "Lines"]
    assert s[0] == {"index": 0, "name": "Invoices", "n_rows": 1, "n_cols": 1}


def test_inspect_reports_sheet_count(client):
    assert client.post("/blobs", content=_xlsx(_two_sheets)).json()["sheets"] == 2
    assert client.post("/blobs", content=_xls()).json()["sheets"] == 1
    assert client.post("/blobs", content=b"a,b\n").json()["sheets"] == 1


def test_cell_types(client):
    assert rows(client, _cached_formula_xlsx(), sheet=0)[1] == ["INV-1", "2026-03-04", 1234.5, True, None, 2.0]


def test_legacy_xls(client):
    assert rows(client, _xls(), 0)[0] == ["Invoice", "Total"]


def test_semicolon_latin1_csv(client):
    raw = "Fournisseur;Total\nCafé Zoé;1234,50\n".encode("latin-1")
    assert rows(client, raw, 0) == [["Fournisseur", "Total"], ["Café Zoé", "1234,50"]]


@pytest.mark.parametrize("d", [",", ";", "\t", "|"])
def test_delimiters_sniffed(client, d):
    assert rows(client, f"a{d}b{d}c\n1{d}2{d}3\n".encode())[1] == ["1", "2", "3"]


def test_utf8_bom_csv(client):
    assert rows(client, "﻿a,b\nÉ,2\n".encode())[1] == ["É", "2"]


def test_ragged_rows_padded(client):
    assert rows(client, b"a,b,c\n1,2\n", 0)[1] == ["1", "2", None]


def test_paging(client):
    r = rows(client, _500(), 0, start=100, end=300)
    assert len(r) == 200 and r[0] == [100.0, "r100"]


def test_csv_paging(client):
    raw = "".join(f"{i},x\n" for i in range(50)).encode()
    assert [r[0] for r in rows(client, raw, 0, 10, 13)] == ["10", "11", "12"]


@pytest.mark.parametrize("p", [{"sheet": 5}, {"sheet": -1}, {"start": -1}, {"start": 5, "end": 5}, {"start": 0, "end": 5001}, {"start": "x"}])
def test_bad_range(client, p):
    sha = _up(client, _xlsx(_two_sheets))
    r = client.post(f"/sheet/{sha}/rows", params=p)
    assert r.status_code == 422 and r.json()["reason"] == "bad_range"


def test_csv_sheet_index_out_of_range(client):
    r = client.post(f"/sheet/{_up(client, b'a,b')}/rows", params={"sheet": 1})
    assert r.status_code == 422 and r.json()["reason"] == "bad_range"


def test_5000_rows_allowed(client):
    assert len(rows(client, b"a,b\n" * 6000, 0, 0, 5000)) == 5000


def test_unknown_blob_404(client):
    assert client.get("/sheet/" + "0" * 64).status_code == 404
    assert client.post("/sheet/" + "0" * 64 + "/rows").status_code == 404


def test_non_spreadsheet_blob_rejected(client, make):
    sha = _up(client, make("png"))
    r = client.get(f"/sheet/{sha}")
    assert r.status_code == 422 and r.json()["reason"] == "unsupported_type"


def _limited(tmp_path, **kw):
    return TestClient(create_app(Limits(**{**Limits.from_env().__dict__, **kw}), tmp_path / "b"))


def test_csv_over_limit_is_too_large(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_CSV_MB", "0")
    with _limited(tmp_path) as c:
        r = c.post("/blobs", content=b"a,b\n" * 10)
        assert r.status_code == 422 and r.json()["reason"] == "too_large"


def test_ole_that_is_not_a_workbook_is_unsupported(client):
    r = client.post("/blobs", content=bytes.fromhex("d0cf11e0a1b11ae1") + b"\x00" * 1024)
    assert r.status_code == 422 and r.json()["reason"] == "unsupported_type"


def test_corrupt_xlsx_is_corrupt(client):
    from conftest import FIXTURES

    r = client.post("/blobs", content=FIXTURES["xlsx"]())  # zip with a bogus workbook.xml
    assert r.status_code == 422 and r.json()["reason"] == "corrupt"


@pytest.mark.parametrize("code,status,reason", [("import time; time.sleep(60)", 503, "timeout"),
                                                ("import os; os.abort()", 422, "corrupt")], ids=["hang", "crash"])
def test_sheet_child_hang_is_503_crash_is_422(tmp_path, monkeypatch, code, status, reason):
    with _limited(tmp_path, sheet_timeout_s=1.0, parse_timeout_s=1.0) as c:
        sha = _up(c, b"a,b\n")
        monkeypatch.setattr(app_mod, "SHEET_CMD", [sys.executable, "-c", code])
        for r in (c.get(f"/sheet/{sha}"), c.post(f"/sheet/{sha}/rows")):
            assert r.status_code == status and r.json()["reason"] == reason
        assert c.get("/healthz").status_code == 200


def _patched_xlsx(dimension: str, far_cell: bool = False) -> bytes:
    """Tiny real xlsx whose sheet1 claims `dimension`; optionally with one cell at XFD1048576."""
    import re
    import zipfile

    def build(wb):
        wb.active["A1"] = 1
        if far_cell:
            wb.active["XFD1048576"] = 2

    src, out = zipfile.ZipFile(io.BytesIO(_xlsx(build))), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for i in src.infolist():
            d = src.read(i.filename)
            if i.filename == "xl/worksheets/sheet1.xml":
                d = re.sub(rb'<dimension ref="[^"]*"\s*/>', f'<dimension ref="{dimension}"/>'.encode(), d)
                assert dimension.encode() in d
            z.writestr(i, d)
    return out.getvalue()


def test_declared_dimension_bomb_is_too_large_at_upload(client):
    r = client.post("/blobs", content=_patched_xlsx("A1:XFD1048576"))
    assert r.status_code == 422 and r.json()["reason"] == "too_large"  # decided from the dimension, before parsing


def test_dimension_bomb_is_too_large_on_sheet_and_rows_if_blob_present(client, monkeypatch):
    sha = _up(client, _patched_xlsx("A1:B2"))  # tiny when admitted
    monkeypatch.setenv("MAX_WORKBOOK_CELLS", "3")  # limit tightened afterwards: the per-request checks still hold
    for r in (client.get(f"/sheet/{sha}"), client.post(f"/sheet/{sha}/rows")):
        assert r.status_code == 422 and r.json()["reason"] == "too_large"


def test_understated_dimension_with_far_cell_is_clean_422(client):
    # declares A1 but holds a cell at XFD1048576: only the parsed size / RLIMIT_AS can stop it. calamine tries a
    # ~512 GB allocation, which aborts the child (SIGABRT); contracts §3 child outcome mapping (R30): corrupt.
    r = client.post("/blobs", content=_patched_xlsx("A1", far_cell=True))
    assert r.status_code == 422 and r.json()["reason"] == "corrupt"
    assert client.get("/healthz").status_code == 200


def test_workbook_total_over_limit_rejected_at_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_WORKBOOK_CELLS", "100")  # each sheet 60 cells < 100, together 120
    with _limited(tmp_path) as c:
        raw = _xlsx(_fill)
        r = c.post("/blobs", content=raw)
        assert r.status_code == 422 and r.json()["reason"] == "too_large"
        assert not [p for p in (tmp_path / "b").iterdir()]  # never cached


def _fill(wb):
    for ws in (wb.active, wb.create_sheet()):
        for _ in range(10):
            ws.append([1] * 6)


def test_nan_and_inf_cells_become_none(client):
    def build(wb):
        wb.active.append([float("nan"), float("inf"), float("-inf"), 1.0])

    r = client.post(f"/sheet/{_up(client, _xlsx(build))}/rows")
    assert r.status_code == 200 and r.json()["rows"] == [[None, None, None, 1.0]]


def test_child_exception_is_corrupt_without_traceback(tmp_path):
    import subprocess

    from parser_svc import sheet

    bad = tmp_path / "x"
    bad.write_bytes(b"a,b\n")
    p = subprocess.run([sys.executable, "-m", "parser_svc.sheet", str(bad), "rows", "x"], capture_output=True, text=True,
                       env={**__import__("os").environ, "PYTHONPATH": str(__import__("pathlib").Path(sheet.__file__).parent.parent)})
    assert p.stdout.strip() == '{"reject": "corrupt"}' and "Traceback" not in p.stderr


def test_charset_detection_reads_only_a_prefix(tmp_path, monkeypatch):
    import charset_normalizer

    from parser_svc import sheet

    seen = []
    real = charset_normalizer.from_bytes
    monkeypatch.setattr(charset_normalizer, "from_bytes", lambda b, *a, **k: (seen.append(len(b)), real(b, *a, **k))[1])
    f = tmp_path / "big.csv"
    f.write_bytes(b"caf\xe9;1\n" * 400_000)  # ~3.6 MB, not valid utf-8
    assert sheet._encoding(f) and seen == [1 << 20]


def test_no_temp_dirs_left(client, tmp_path):
    rows(client, b"a,b\n", 0)
    client.get(f"/sheet/{_up(client, _xls())}")
    assert not list(tmp_path.glob("sheet-*")) and not list(tmp_path.glob("pages-*"))  # scratch = cache dir's parent
