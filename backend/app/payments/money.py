"""Decimal-string <-> minor-unit money conversion.

Bachs speaks decimal strings at currency precision ("29.00", never minor
units, never floats). Internally subscription amounts are stored as
integer cents. All conversions go through Decimal.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_CENT = Decimal("0.01")


def parse_minor(value: str | int | Decimal) -> int:
    """Parse a decimal amount string into minor units (cents/kobo)."""
    if isinstance(value, bool):
        raise ValueError("amount must be a decimal string")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("amount must be a decimal string") from exc
    if not amount.is_finite():
        raise ValueError("amount must be a finite number")
    quantised = amount.quantize(_CENT, rounding=ROUND_HALF_UP)
    # Reject inputs with more precision than minor units instead of
    # silently rounding money (e.g. "10.005").
    if amount != quantised:
        raise ValueError("amount must have at most 2 decimal places")
    return int(quantised * 100)


def format_minor(minor: int) -> str:
    """Format minor units as a Bachs-style decimal string ("29.00")."""
    sign = "-" if minor < 0 else ""
    absolute = abs(int(minor))
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


# Currency-specific names (identical conventions; kept for call-site clarity).
parse_usd_to_cents = parse_minor
format_usd_cents = format_minor
parse_ngn_to_kobo = parse_minor
format_kobo = format_minor


def subscription_price_cents(settings) -> int:
    """Configured subscription price in USD cents (0 when unusable)."""
    try:
        price = int(getattr(settings, "subscription_price_usd_cents", 0) or 0)
    except (TypeError, ValueError):
        return 0
    return price if price > 0 else 0
