"""Runs in a throwaway child process (see app.run_child): reads untrusted workbooks and CSVs.

Usage: python -m parser_svc.sheet <path> meta <scratchdir>
       python -m parser_svc.sheet <path> rows <sheet> <start> <end> <scratchdir>
The kind is sniffed here, in the child.
`meta` prints {"sheets": [{index, name, n_rows, n_cols}]}; `rows` writes {"rows": ...} to <scratchdir>/rows.json
(tmpfs, not stdout; the parent sends these bytes as the response body) and prints a one-line manifest.

Bounds: calamine has no streaming cap, so the child runs under RLIMIT_AS/RLIMIT_FSIZE (limits.child_main) and
the parent's deadline; the 2M-cell limit is checked from the parsed dimensions before any row is converted.
Rows per call: at most max_rows(n_cols) = min(5000, MAX_CELLS_PER_CALL // n_cols) rows may be requested
(end - start), with n_cols from sheets_meta; more -> Reject("bad_range", {"max_rows": N}). For a CSV, n_cols
is the widest row of the requested window, which never exceeds the meta value, so callers using the meta
value always pass. Hitting this child's own RLIMIT_AS/RLIMIT_FSIZE on a rows request is also bad_range.
"""
import codecs
import csv
import datetime as dt
import json
import math
import os
import re
import sys
import zipfile
from itertools import islice
from pathlib import Path

from python_calamine import CalamineWorkbook

from .limits import Limits, Reject, as_reject, child_main
from .sniff import sniff

_DELIMS = ",;\t|"
MAX_CELLS_PER_CALL = 500_000  # one rows response; callers page smaller
MAX_ROWS_PER_CALL = 5000


def max_rows(n_cols: int) -> int:
    return min(MAX_ROWS_PER_CALL, MAX_CELLS_PER_CALL // max(n_cols, 1))


def _too_many_rows(n_cols: int) -> Reject:
    return Reject("bad_range", {"max_rows": max_rows(n_cols)})


def open_workbook(path: Path, kind: str, scratch: Path) -> CalamineWorkbook:
    """calamine picks its reader from the extension and, without one, tries every format (an ODS with a
    decoy xl/workbook.xml would be read as ODS). Open through a link named for the sniffed kind instead."""
    link = scratch / f"workbook.{kind}"
    os.symlink(path.resolve(), link)
    try:
        return CalamineWorkbook.from_path(str(link))
    except Exception as e:
        err = as_reject(e)
        raise (Reject("unsupported_type") if kind == "xls" and isinstance(err, Reject) else err) from None
    finally:
        link.unlink()


def _cell(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return None if v == "" else v
    if isinstance(v, (int, float)):
        if not math.isfinite(v):
            return None  # NaN/inf are not JSON
        return int(v) if v == int(v) and abs(v) < 2**53 else float(v)  # 1001, not 1001.0
    if isinstance(v, (dt.date, dt.time, dt.datetime)):
        return v.isoformat()
    return str(v)  # timedelta etc.


def _pad(rows: list[list]) -> list[list]:
    w = max((len(r) for r in rows), default=0)
    return [r + [None] * (w - len(r)) for r in rows]


def _encoding(path: Path) -> str:
    with open(path, "rb") as f:
        if f.read(2) in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
            return "utf-16"  # the BOM picks the byte order and is consumed
    dec = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):
                dec.decode(chunk)
        dec.decode(b"", final=True)
        return "utf-8-sig"
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    with open(path, "rb") as f:
        best = from_bytes(f.read(1 << 20)).best()  # 1 MB prefix: detection cost must not scale with a 200 MB file
    return best.encoding if best else "latin-1"


def _delimiter(sample: str) -> str:
    lines = sample.splitlines()[:20]
    best, score = ",", 0
    for d in _DELIMS:  # score = lines agreeing with the first line's field count; ties keep the earlier delimiter
        counts = [len(r) for r in csv.reader(lines, delimiter=d)]
        s = sum(c == counts[0] for c in counts) if counts and counts[0] > 1 else 0
        if s > score:
            best, score = d, s
    return best


def _csv_reader(path: Path, limits: Limits):
    if path.stat().st_size > limits.max_csv_bytes:
        raise Reject("too_large")
    enc = _encoding(path)
    with open(path, encoding=enc, errors="replace", newline="") as f:
        d = _delimiter(f.read(65536))
    f = open(path, encoding=enc, errors="replace", newline="")
    return f, csv.reader(f, delimiter=d)


def _dims(s) -> tuple[int, int]:
    """Rows and columns counted from A1. (calamine's total_height/total_width are off by one, so use end.)"""
    return (s.end[0] + 1, s.end[1] + 1) if s.height and s.width else (0, 0)


def _col(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


_DIM = re.compile(rb'<dimension\s+ref="([A-Za-z]+)(\d+)(?::([A-Za-z]+)(\d+))?"')


def declared_cells(path: Path, kind: str) -> int:
    """Sum of the `<dimension ref>` areas the xlsx sheets claim, read from each sheet's first bytes without
    parsing it. A lying file can understate this; the post-parse check and RLIMIT_AS still bound it."""
    if kind != "xlsx":
        return 0
    total = 0
    with zipfile.ZipFile(path) as z:
        for i in z.infolist():
            if i.filename.startswith("xl/worksheets/") and i.filename.endswith(".xml"):
                with z.open(i) as f:
                    m = _DIM.search(f.read(8192))
                if m:
                    c1, r1, c2, r2 = m.groups()
                    total += (_col((c2 or c1).decode()) * int((r2 or r1).decode()))  # counted from A1, like _dims
    return total


def meta(path: Path, kind: str, limits: Limits, scratch: Path) -> list[dict]:
    if kind == "csv":
        f, r = _csv_reader(path, limits)
        with f:
            n = w = 0
            for row in r:
                n, w = n + 1, max(w, len(row))
        return [{"index": 0, "name": "csv", "n_rows": n, "n_cols": w}]
    if declared_cells(path, kind) > limits.max_workbook_cells:
        raise Reject("too_large")  # before calamine parses anything
    wb, out, cells = open_workbook(path, kind, scratch), [], 0
    for i, name in enumerate(wb.sheet_names):
        s = wb.get_sheet_by_index(i)
        h, w = _dims(s)
        cells += h * w
        if cells > limits.max_workbook_cells:
            raise Reject("too_large")
        out.append({"index": i, "name": name, "n_rows": h, "n_cols": w})
    return out


def rows(path: Path, kind: str, sheet: int, start: int, end: int, limits: Limits, scratch: Path) -> list[list]:
    if kind == "csv":
        if sheet != 0:
            raise Reject("bad_range")
        f, r = _csv_reader(path, limits)
        out, w = [], 0
        with f:
            for row in islice(r, start, end):
                w = max(w, len(row))
                if end - start > max_rows(w):  # checked as rows arrive: a wide row is never held for long
                    raise _too_many_rows(w)
                out.append([_cell(c) for c in row])
        return _pad(out)
    if declared_cells(path, kind) > limits.max_workbook_cells:
        raise Reject("too_large")
    wb = open_workbook(path, kind, scratch)
    if not 0 <= sheet < len(wb.sheet_names):
        raise Reject("bad_range")
    s = wb.get_sheet_by_index(sheet)
    h, w = _dims(s)
    if h * w > limits.max_workbook_cells:
        raise Reject("too_large")
    if end - start > max_rows(w):
        raise _too_many_rows(w)
    return _pad([[_cell(c) for c in row] for row in s.to_python(skip_empty_area=False, nrows=end)[start:end]])


def _main(limits: Limits) -> dict:
    path, mode, scratch = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[-1])
    with open(path, "rb") as f:
        kind = sniff(f.read(8192), path, limits)
    if kind not in ("xlsx", "xls", "csv"):
        raise Reject("unsupported_type")
    if mode == "meta":
        return {"sheets": meta(path, kind, limits, scratch)}
    a, b, c = (int(x) for x in sys.argv[3:6])
    (scratch / "rows.json").write_text(json.dumps({"rows": rows(path, kind, a, b, c, limits, scratch)}))
    return {"ok": True}


if __name__ == "__main__":
    child_main(_main, "bad_range" if sys.argv[2:3] == ["rows"] else "too_large")
