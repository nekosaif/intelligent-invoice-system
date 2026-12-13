"""SROIE 2019 (rth/sroie-2019-v2; licence unclear, downloaded by script, never redistributed). Scored: supplier, date, total."""
import re
from datetime import date
from pathlib import Path

from eval.metrics import parse_money

from . import Sample

HF_ID = "rth/sroie-2019-v2"
FIELDS = ["supplier_name", "invoice_date", "total"]
MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}


def to_iso(s: str | None) -> str | None:
    """Malaysian receipts: day first. Unparseable text is kept raw so it scores as wrong rather than vanishing."""
    if not s or not s.strip():
        return None
    s = s.strip()
    try:
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
        if m:
            m = m.groups()
            return date(int(m[0]), int(m[1]), int(m[2])).isoformat()
        m = re.fullmatch(r"(\d{1,2})[-/. ]+(\d{1,2}|[A-Za-z]{3})[A-Za-z]*[-/. ,]+(\d{2,4})", s)
        if m:
            d, mo, y = m.groups()
            y = int(y) + 2000 * (len(y) == 2)
            if mo.isdigit() and int(mo) > 12 >= int(d):  # the odd US-ordered record ('4/22/2018'): only unambiguous when the month slot exceeds 12
                d, mo = mo, d
            return date(y, int(mo) if mo.isdigit() else MONTHS[mo.upper()], int(d)).isoformat()
    except (ValueError, KeyError):
        pass
    return s


def map_truth(ent: dict) -> dict:
    total = parse_money(ent.get("total")) if ent.get("total") else None
    return {"supplier_name": (ent.get("company") or "").strip() or None, "invoice_date": to_iso(ent.get("date")), "total": None if total is None else format(total, "f")}


def _download(split: str, root: Path):
    from datasets import load_dataset
    return load_dataset(HF_ID, split=split, cache_dir=str(root / "hf"))


def load(split: str, limit: int | None, root: Path, records=None) -> list[Sample]:
    records = records if records is not None else _download(split, root)
    out_dir = root / "sroie" / split
    out_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for i, rec in enumerate(records):
        if limit is not None and i >= limit:
            break
        img = out_dir / f"{i:04d}.png"
        if not img.exists():
            rec["image"].convert("RGB").save(img)
        out.append(Sample(id=f"{i:04d}", files=[img], truth=map_truth(rec["objects"]["entities"]), scored_fields=FIELDS, split=split))
    return out
