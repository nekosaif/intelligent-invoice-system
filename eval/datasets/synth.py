import json
import re
from pathlib import Path

from . import Sample

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency", "line_items"]


def load(split: str, limit: int | None, root: Path, scan: bool = False) -> list[Sample]:
    """split is the template split (dev or test) recorded in truth.json. scan=True returns the degraded PNG pages."""
    out = []
    for tp in sorted(root.glob("[0-9][0-9][0-9][0-9]/truth.json")):
        truth = json.loads(tp.read_text())
        if truth["split"] != split:
            continue
        d = tp.parent
        files = sorted(d.glob("scan*.png"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 1)) if scan else [d / "clean.pdf"]
        out.append(Sample(id=d.name, files=files, truth=truth, scored_fields=FIELDS, split=split, pages=truth.get("pages", 1)))
    return out[:limit]
