"""NGN <-> kobo conversion.

Bachs speaks decimal strings at currency precision ("200.00", never minor
units, never floats). Internally the wallet ledger stores integer kobo so
balances are exact. All conversions go through Decimal.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

#: Bachs minimum for an NGN checkout amount (MerchantIntent minimum_amount).
MIN_TOPUP_KOBO = 100 * 100
#: Hard ceiling for a single top-up (well below the NGN 5,000,000 deposit
#: review limit, and far above any plausible lesson-funding amount).
MAX_TOPUP_KOBO = 500_000 * 100

_CENT = Decimal("0.01")


def parse_ngn_to_kobo(value: str | int | Decimal) -> int:
    """Parse a decimal NGN amount into kobo. Raises ValueError on bad input."""
    if isinstance(value, bool):
        raise ValueError("amount must be a decimal string")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("amount must be a decimal string") from exc
    if not amount.is_finite():
        raise ValueError("amount must be a finite number")
    quantised = amount.quantize(_CENT, rounding=ROUND_HALF_UP)
    # Reject inputs with more precision than kobo instead of silently
    # rounding a payer's money (e.g. "10.005").
    if amount != quantised:
        raise ValueError("amount must have at most 2 decimal places")
    return int(quantised * 100)


def format_kobo(kobo: int) -> str:
    """Format integer kobo as a Bachs-style decimal string ("200.00")."""
    sign = "-" if kobo < 0 else ""
    absolute = abs(int(kobo))
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def price_per_minute_kobo(settings) -> int:
    """Configured live-tutorial price per minute in kobo (0 when unusable)."""
    for raw in (
        getattr(settings, "live_tutorial_price_per_minute_ngn", ""),
        getattr(settings, "live_lesson_price_ngn", ""),
    ):
        if raw in (None, ""):
            continue
        try:
            price = parse_ngn_to_kobo(raw)
        except ValueError:
            continue
        if price > 0:
            return price
    return 0


def lesson_price_kobo(settings) -> int:
    """Backwards-compatible alias for the per-minute price."""
    return price_per_minute_kobo(settings)
