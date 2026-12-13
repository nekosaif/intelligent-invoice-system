from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from docintel.api.invoices import if_match, parse_value, validation_meta, wire


@pytest.mark.parametrize(
    ("d", "s"),
    [
        ("115.0500", "115.05"),
        ("115", "115.00"),
        ("1E+2", "100.00"),
        ("0.1234", "0.1234"),
        ("-45.5000", "-45.50"),
        ("0", "0.00"),
        ("1E-7", "0.0000001"),  # never exponent notation: one helper, money.to_wire (A9)
    ],
)
def test_money_wire(d: str, s: str) -> None:
    assert wire(Decimal(d)) == s


def test_wire() -> None:
    assert (wire(None), wire(date(2026, 3, 4)), wire(Decimal("7")), wire("x")) == (
        None,
        "2026-03-04",
        "7.00",
        "x",
    )


def test_parse_value() -> None:
    assert parse_value("total", " 1234.5 ") == Decimal("1234.5")
    assert parse_value("currency", "eur") == "EUR"
    assert parse_value("invoice_date", "2026-02-28") == date(2026, 2, 28)
    assert parse_value("supplier_name", "  ") is None and parse_value("tax", None) is None
    for name, raw in [("total", "1,234.50"), ("invoice_date", "2026-02-30"), ("currency", "E")]:
        with pytest.raises(HTTPException) as e:
            parse_value(name, raw, "where")
        detail: object = e.value.detail
        assert e.value.status_code == 422 and detail == {"code": "invalid_value", "detail": "where"}


@pytest.mark.parametrize(("h", "v"), [("3", 3), ('"3"', 3), ('W/"12"', 12)])
def test_if_match(h: str, v: int) -> None:
    assert if_match(h) == v


@pytest.mark.parametrize("h", [None, "", "abc", "-1", "²", "1" * 12])
def test_if_match_missing(h: str | None) -> None:
    with pytest.raises(HTTPException) as e:
        if_match(h)
    assert e.value.status_code == 428


def test_human_fields_are_settled_for_validation() -> None:
    meta = {
        "invoice_date": {"source": "human", "confidence": 1.0, "notes": ["ambiguous_date"]},
        "total": {"source": "model", "confidence": 0.4, "rejected": {"value": "9", "reason": "x"}},
    }
    assert validation_meta(meta) == {"invoice_date": {"confidence": 1.0}, "total": meta["total"]}
