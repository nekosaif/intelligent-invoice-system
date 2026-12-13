"""Money on the wire (ruling R46, contracts §8): decimal strings, never JSON numbers."""

from decimal import Decimal

_CENT = Decimal("0.01")


def to_wire(d: Decimal | None) -> str | None:
    """Two decimals unless the value has more significant ones, never exponent notation:
    250.0000 -> "250.00", 12.3456 -> "12.3456", 0.125 -> "0.125", 1E+2 -> "100.00"."""
    if d is None:
        return None
    n = d.normalize()
    exp = n.as_tuple().exponent
    if not isinstance(exp, int):  # NaN or Infinity: never a stored amount
        raise ValueError(f"not a finite amount: {d}")
    return format(n.quantize(_CENT) if exp > -2 else n, "f")
