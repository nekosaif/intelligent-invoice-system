"""CORD v2 (naver-clova-ix/cord-v2, CC BY 4.0). Scored: line items, subtotal, tax, total."""
import json
from pathlib import Path

from eval.metrics import parse_money

from . import Sample

HF_ID = "naver-clova-ix/cord-v2"
FIELDS = ["subtotal", "tax", "total", "line_items"]


def _money(v):
    if isinstance(v, list):  # CORD sometimes keeps several tokens (['6,818', '0']): the first is the field
        v = v[0] if v else None
    d =parse_money(v, dot_thousands=True) if v not in (None, "") else None  # CORD prints '60.000' for 60000
    return None if d is None else format(d, "f")


def _items(menu, sub: bool = False) -> list[dict]:
    rows = []
    for m in [menu] if isinstance(menu, dict) else (menu or []):
        if m.get("nm") and not (sub and m.get("price") in (None, "")):  # unpriced sub-lines are modifiers ('100%', 'Less Ice'), not rows
            rows.append({"description": m["nm"], "quantity": _money(m.get("cnt")), "unit_price": _money(m.get("unitprice")), "amount": _money(m.get("price"))})
        rows += _items(m.get("sub"), True)  # priced sub-lines (toppings etc.) are rows of their own
    return rows


def map_truth(gt_parse: dict) -> dict:
    sub, tot = gt_parse.get("sub_total") or {}, gt_parse.get("total") or {}
    return {"line_items": _items(gt_parse.get("menu")), "subtotal": _money(sub.get("subtotal_price")), "tax": _money(sub.get("tax_price")), "total": _money(tot.get("total_price"))}


def _download(split: str, root: Path):
    from datasets import load_dataset
    return load_dataset(HF_ID, split=split, cache_dir=str(root / "hf"))


def load(split: str, limit: int | None, root: Path, records=None) -> list[Sample]:
    records = records if records is not None else _download(split, root)
    out_dir = root / "cord" / split
    out_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for i, rec in enumerate(records):
        if limit is not None and i >= limit:
            break
        img = out_dir / f"{i:04d}.png"
        if not img.exists():
            rec["image"].convert("RGB").save(img)
        out.append(Sample(id=f"{i:04d}", files=[img], truth=map_truth(json.loads(rec["ground_truth"])["gt_parse"]), scored_fields=FIELDS, split=split))
    return out
