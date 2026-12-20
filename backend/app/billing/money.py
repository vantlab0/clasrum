"""Integer minor-unit money helpers shared by the billing API and Flutter DTOs."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
    "NGN": "₦",
}

#: All supported tutoring currencies use two decimal places. Kept explicit so
#: a future zero-decimal currency cannot silently be divided by 100.
CURRENCY_MINOR_UNITS: dict[str, int] = {
    "USD": 2,
    "GBP": 2,
    "EUR": 2,
    "NGN": 2,
}


def minor_unit_exponent(currency: str) -> int:
    return CURRENCY_MINOR_UNITS.get((currency or "USD").upper(), 2)


def format_price(minor: int, currency: str = "USD") -> str:
    """Format integer minor units for display ("$12.99")."""
    currency = (currency or "USD").upper()
    exponent = minor_unit_exponent(currency)
    divisor = 10**exponent
    amount = abs(int(minor)) / divisor
    symbol = CURRENCY_SYMBOLS.get(currency, currency + " ")
    sign = "-" if int(minor) < 0 else ""
    return f"{sign}{symbol}{amount:,.{exponent}f}"


def parse_price(value: str | int | Decimal, currency: str = "USD") -> int:
    """Parse a decimal amount into minor units (never floats)."""
    if isinstance(value, bool):
        raise ValueError("amount must be a decimal string")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("amount must be a decimal string") from exc
    if not amount.is_finite():
        raise ValueError("amount must be finite")
    exponent = minor_unit_exponent(currency)
    quantum = Decimal(1).scaleb(-exponent)
    quantised = amount.quantize(quantum, rounding=ROUND_HALF_UP)
    if amount != quantised:
        raise ValueError(f"amount has more than {exponent} decimal places")
    return int(quantised.scaleb(exponent))


__all__ = [
    "CURRENCY_MINOR_UNITS",
    "CURRENCY_SYMBOLS",
    "format_price",
    "minor_unit_exponent",
    "parse_price",
]
