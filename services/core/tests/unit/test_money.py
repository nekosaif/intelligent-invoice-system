from decimal import Decimal

import pytest

from docintel.money import to_wire


@pytest.mark.parametrize(
    ("d", "s"),
    [
        ("250.0000", "250.00"),
        ("12.3456", "12.3456"),
        ("0.125", "0.125"),
        ("115.0500", "115.05"),
        ("115", "115.00"),
        ("1E+2", "100.00"),
        ("1.5E+3", "1500.00"),
        ("1E-4", "0.0001"),
        ("-45.5000", "-45.50"),
        ("0", "0.00"),
        ("0.0000", "0.00"),
        ("99999999999999.9999", "99999999999999.9999"),  # NUMERIC(18,4) max
    ],
)
def test_to_wire(d: str, s: str) -> None:
    assert to_wire(Decimal(d)) == s


def test_none_and_non_finite() -> None:
    assert to_wire(None) is None
    for bad in ("NaN", "Infinity"):
        with pytest.raises(ValueError, match="not a finite amount"):
            to_wire(Decimal(bad))
