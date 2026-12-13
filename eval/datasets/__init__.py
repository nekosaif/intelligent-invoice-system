"""Dataset loaders. Real datasets download on first use into data/ (gitignored) and are never copied into the repo."""
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

DATA = Path(__file__).resolve().parents[2] / "data"


class Sample(BaseModel):
    id: str
    files: list[Path]
    truth: dict
    scored_fields: list[str]
    split: str
    pages: int = 1  # pages of the document, for per-page timing and the dry-run estimate


def load(name: Literal["synth", "synth_scan", "cord", "sroie"], split: str, limit: int | None = None, data_dir: Path | None = None) -> list[Sample]:
    from . import cord, sroie, synth  # lazy: cord and sroie import the (heavy) datasets package
    root = data_dir or DATA
    if name in ("synth", "synth_scan"):
        return synth.load(split, limit, root / "synth", scan=name == "synth_scan")
    return {"cord": cord, "sroie": sroie}[name].load(split, limit, root)
