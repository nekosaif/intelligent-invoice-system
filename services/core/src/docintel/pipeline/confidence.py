"""Per-field confidence from provider-independent signals (spec §7.4).

Signals: grounding status, reader confidence, second-reader agreement, arithmetic, source and
ambiguity. A logistic model over them; coefficients in calibration.json (hand-set until
`make calibrate` fits them). Token log-probabilities are deliberately not used (spec §7.4).

For callers:
- `features()` returns exactly the calibration feature names; record them as the field's
  signals (eval/calibrate.py fits on those). Pass `source` (the page source of the field's
  evidence) and `ocr_conf_known=False` for a paddleocr_vl page: the defaults assume an OCR page
  with real span confidences, so omitting them loses the text-layer/sheet and R15 signals.
- Use `agreements(grounded, second)`, not `agree(..., None)`: a None second read must give
  "not run" for every field, while `agree(name, g, None)` means "the second reader read null".
"""

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Final

from docintel.ai.schema import HeaderFields, LineItem
from docintel.pipeline.ground import Grounded, _norm, normalize_number, normalize_supplier
from docintel.validation.arith import line_failures, sum_matches_total, sum_verdict, totals_ok

CALIBRATION = Path(__file__).with_name("calibration.json")
INFERRED_CAP = 0.60  # spec §7.2: a bare currency symbol is a guess at best
# I5: a day/month order the document did not settle is a guess too, so never above review.
AMBIGUOUS_CAP = 0.60
DEFAULT_OCR_CONF_NEUTRAL = 0.85  # fallback; eval/calibrate.py writes ocr_conf_neutral
NOT_RUN: Final = object()  # agree(): the second reader did not run

_MONEY = {"subtotal", "tax", "total"}
_CENT = Decimal("0.01")


@cache
def load_calibration() -> dict[str, float]:
    data: dict[str, float] = json.loads(CALIBRATION.read_text())
    return data


def _money(v: object) -> Decimal | None:
    """2-decimal Decimal, or None when v is not a usable number (a model 1e30, "abc")."""
    try:
        d = v if isinstance(v, Decimal) else Decimal(str(v))
        return d.quantize(_CENT) if d.is_finite() else None
    except InvalidOperation:
        return None


def _day(v: object) -> date | None:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def _normal(name: str, v: object) -> object:
    if name in _MONEY:
        return _money(v)
    if name == "invoice_date":
        return _day(v)
    if name == "invoice_number":
        return normalize_number(str(v))
    if name == "currency":
        return str(v).strip().upper()
    # spec §8 party normal form (legal suffixes dropped), then ground.py's text form (accents
    # and spaces folded): "Café Noir Ltd" agrees with "Cafe Noir"
    return _norm(normalize_supplier(str(v)))[0]


def agree(name: str, a: Grounded, b_value: object) -> bool | None:
    """Does the second reader's value equal the grounded one, after normalization?"""
    # R55: a null on either side is no second opinion (None, neutral), never a disagreement;
    # only two values that differ after normalization disagree.
    if b_value is NOT_RUN or a.value is None or b_value is None:
        return None
    na, nb = _normal(name, a.value), _normal(name, b_value)
    return na is not None and na == nb


def agreements(
    grounded: Mapping[str, Grounded], second: HeaderFields | None
) -> dict[str, bool | None]:
    """agree() per header field; all None when the second read did not run or failed."""
    return {
        name: agree(name, g, NOT_RUN if second is None else getattr(second, name).value)
        for name, g in grounded.items()
        if name in HeaderFields.model_fields
    }


def _combine(checks: Sequence[bool]) -> bool | None:
    return None if not checks else all(checks)


def arithmetic_ok(
    name: str, inv: Mapping[str, Decimal | None], lines: Sequence[LineItem]
) -> bool | None:
    """Spec §8 checks a field takes part in; False if any fails, None if none applies.

    subtotal: Σ line amounts vs subtotal (skipped when Σ matches total: tax-inclusive lines)
              and subtotal + tax vs total.
    tax:      subtotal + tax vs total.
    total:    subtotal + tax vs total; Σ line amounts matching total counts as a pass.
    line_items: |quantity * unit_price - amount| ≤ 0.02 for every row that has all three.
    """
    if name == "line_items":
        rows = [(it.quantity, it.unit_price, it.amount) for it in lines]
        failed = set(line_failures(rows))
        return _combine([i not in failed for i, r in enumerate(rows) if None not in r])
    if name not in _MONEY:
        return None
    sub, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    checks: list[bool] = []
    if (t := totals_ok(sub, tax, total)) is not None:
        checks.append(t)
    amounts = [it.amount for it in lines]
    verdict = sum_verdict(amounts, sub, total)
    if name == "subtotal" and verdict in ("ok", "mismatch"):
        checks.append(verdict == "ok")
    if name == "total" and sum_matches_total(amounts, total):
        checks.append(True)
    return _combine(checks)


def features(
    name: str,
    g: Grounded,
    agreement: bool | None,
    arith: bool | None,
    *,
    source: str = "ocr",
    ocr_conf_known: bool = True,
) -> dict[str, float]:
    """The calibration features of one field.

    Grounding enters by status only: g.score is 0.9 for a merged-word match and 1.0 for a folded
    OCR-confusion match, so it does not rank quality. ocr_conf_known=False (a reader whose span
    confidence is synthetic, such as paddleocr_vl) puts the calibration's neutral value in.
    """
    neutral = load_calibration().get("ocr_conf_neutral", DEFAULT_OCR_CONF_NEUTRAL)
    return {
        "bias": 1.0,
        "grounded_exact": float(g.status == "exact"),
        "grounded_fuzzy": float(g.status == "fuzzy"),
        "inferred": float(g.status == "inferred"),
        "ocr_conf": g.ocr_conf if ocr_conf_known or source != "ocr" else neutral,
        "agree": float(agreement is True),
        "disagree": float(agreement is False),
        "arith_ok": float(arith is True),
        "arith_fail": float(arith is False),
        "source_text_layer": float(source == "text_layer"),
        "source_sheet": float(source == "sheet"),
        "ambiguous": float("ambiguous_date" in g.notes),
    }


def score(feats: Mapping[str, float], coeffs: Mapping[str, float]) -> float:
    """Logistic over the features. A null value (no grounding status set) scores 0.0; an
    inferred value is capped at INFERRED_CAP and an ambiguous date at AMBIGUOUS_CAP."""
    if not (feats["grounded_exact"] or feats["grounded_fuzzy"] or feats["inferred"]):
        return 0.0
    z = sum(coeffs[k] * v for k, v in feats.items())  # feature keys only: coeffs has extras
    p = 1.0 / (1.0 + math.exp(-max(z, -700.0)))  # exp overflows past ~709
    if feats["inferred"]:
        p = min(p, INFERRED_CAP)
    return min(p, AMBIGUOUS_CAP) if feats["ambiguous"] else p
