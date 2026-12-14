"""Per-minute live-tutorial billing (server-authoritative).

Model: minutes are **prepaid**. Starting (or resuming) a live session
debits the next minute up front; the realtime hub then ticks every 60s of
connected session time and debits the following minute. If the balance
cannot cover the next minute the hub ends the lesson and the client shows
the top-up alert — the student never runs a negative balance and never
consumes an unpaid minute.

Disconnecting mid-minute banks the unused seconds as
``billing_credit_seconds`` in the lesson metadata; the next session first
consumes that credit before debiting a new minute. Billed minutes are
tracked per lesson in metadata (``billing_minutes``) and mirrored by
unique ledger references, so reconnects/superseded sockets cannot
double-charge a minute.

All functions take an already-open session and flush only — committing is
the caller's transaction boundary (the hub uses ``session_scope``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Lesson
from app.payments import service as wallet_service
from app.payments.money import price_per_minute_kobo, price_per_minute_usd_cents

logger = logging.getLogger(__name__)

MINUTE_SECONDS = 60


@dataclass
class BillingDecision:
    enabled: bool
    allowed: bool
    credit_seconds: int = 0
    balance_kobo: int = 0
    price_kobo: int = 0
    minute_index: int | None = None
    billed_minutes: int = 0
    # Dual-pool fields: currency actually billed ("NGN" | "USD") and that
    # pool's balance/price in minor units. balance_kobo/price_kobo remain
    # the NGN pool figures for backwards compatibility.
    currency: str = "NGN"
    balance_minor: int = 0
    price_minor: int = 0


def _choose_pool(wallet, settings: Settings) -> tuple[str, int]:
    """Pick the billing pool for the next minute.

    USD pool wins when it covers a minute (US-market wallets); otherwise
    NGN. When neither covers, report USD if the user holds any USD balance
    (so the top-up prompt shows the USD price they actually use), else NGN.
    """
    usd_price = price_per_minute_usd_cents(settings)
    ngn_price = price_per_minute_kobo(settings)
    usd_balance = int(getattr(wallet, "balance_usd_cents", 0) or 0)
    ngn_balance = int(wallet.balance_kobo or 0)
    if usd_price > 0 and usd_balance >= usd_price:
        return "USD", usd_price
    if ngn_price > 0 and ngn_balance >= ngn_price:
        return "NGN", ngn_price
    if usd_price > 0 and usd_balance > 0:
        return "USD", usd_price
    return "NGN", ngn_price


def _metadata(lesson: Lesson) -> dict:
    return dict(lesson.session_metadata or {})


def _billed_minutes(lesson: Lesson) -> int:
    try:
        return max(0, int(_metadata(lesson).get("billing_minutes") or 0))
    except (TypeError, ValueError):
        return 0


def _credit_seconds(lesson: Lesson) -> int:
    try:
        seconds = int(_metadata(lesson).get("billing_credit_seconds") or 0)
    except (TypeError, ValueError):
        return 0
    return min(MINUTE_SECONDS - 1, max(0, seconds))


async def begin_live_billing(
    db: AsyncSession, student_id: str, lesson_id: str, settings: Settings
) -> BillingDecision:
    """Gate a live session start: consume banked credit or debit minute 1/next."""
    price = price_per_minute_kobo(settings)
    if not settings.payments_ready or price <= 0:
        return BillingDecision(enabled=False, allowed=True, price_kobo=price)

    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        return BillingDecision(
            enabled=True, allowed=False, price_kobo=price
        )

    credit = _credit_seconds(lesson)
    wallet = await wallet_service.ensure_wallet(db, student_id)
    billed = _billed_minutes(lesson)
    if credit > 0:
        _cur, _price = _choose_pool(wallet, settings)
        _cur = str(_metadata(lesson).get("billing_currency") or _cur).upper()
        if _cur not in {"NGN", "USD"}:
            _cur = "NGN"
        _bal = wallet.balance_usd_cents if _cur == "USD" else wallet.balance_kobo
        _price = price_per_minute_usd_cents(settings) if _cur == "USD" else price
        meta = _metadata(lesson)
        meta["billing_credit_seconds"] = 0
        lesson.session_metadata = meta
        await db.flush()
        logger.info(
            "live billing resumes with credit lesson=%s seconds=%s billed=%s",
            lesson_id,
            credit,
            billed,
        )
        return BillingDecision(
            enabled=True,
            allowed=True,
            credit_seconds=credit,
            balance_kobo=wallet.balance_kobo,
            price_kobo=price,
            minute_index=billed if billed > 0 else None,
            billed_minutes=billed,
            currency=_cur,
            balance_minor=int(_bal or 0),
            price_minor=int(_price or 0),
        )

    return await _debit_next_minute(db, student_id, lesson, settings)


async def charge_next_minute(
    db: AsyncSession, student_id: str, lesson_id: str, settings: Settings
) -> BillingDecision:
    """Debit the next prepaid minute at a tick boundary (no credit path)."""
    price = price_per_minute_kobo(settings)
    if not settings.payments_ready or price <= 0:
        return BillingDecision(enabled=False, allowed=True, price_kobo=price)
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        return BillingDecision(enabled=True, allowed=False, price_kobo=price)
    return await _debit_next_minute(db, student_id, lesson, settings)


async def _debit_next_minute(
    db: AsyncSession, student_id: str, lesson: Lesson, settings: Settings
) -> BillingDecision:
    wallet = await wallet_service.ensure_wallet(db, student_id)
    currency, price = _choose_pool(wallet, settings)
    billed = _billed_minutes(lesson)
    txn = await wallet_service.debit_for_lesson_minute(
        db, student_id, lesson.id, billed + 1, price, currency=currency
    )
    balance_minor_now = (
        wallet.balance_usd_cents if currency == "USD" else wallet.balance_kobo
    )
    if txn is None:
        logger.info(
            "live billing exhausted lesson=%s currency=%s balance_kobo=%s balance_usd_cents=%s price_minor=%s",
            lesson.id, currency, wallet.balance_kobo,
            getattr(wallet, "balance_usd_cents", 0), price,
        )
        return BillingDecision(
            enabled=True,
            allowed=False,
            balance_kobo=wallet.balance_kobo,
            price_kobo=price_per_minute_kobo(settings),
            billed_minutes=billed,
            currency=currency,
            balance_minor=int(balance_minor_now or 0),
            price_minor=int(price or 0),
        )
    billed += 1
    meta = _metadata(lesson)
    meta["billing_minutes"] = billed
    meta["billing_credit_seconds"] = 0
    meta["billing_currency"] = currency
    if currency == "USD":
        meta["billed_total_usd_cents"] = int(meta.get("billed_total_usd_cents") or 0) + price
    else:
        meta["billed_total_kobo"] = int(meta.get("billed_total_kobo") or 0) + price
    lesson.session_metadata = meta
    await db.flush()
    await db.refresh(wallet)
    balance_minor_now = (
        wallet.balance_usd_cents if currency == "USD" else wallet.balance_kobo
    )
    return BillingDecision(
        enabled=True,
        allowed=True,
        balance_kobo=wallet.balance_kobo,
        price_kobo=price_per_minute_kobo(settings),
        minute_index=billed,
        billed_minutes=billed,
        currency=currency,
        balance_minor=int(balance_minor_now or 0),
        price_minor=int(price or 0),
    )


async def store_billing_credit(
    db: AsyncSession, lesson_id: str, seconds: float
) -> None:
    """Bank the unused remainder of a prepaid minute for the next session."""
    whole = int(seconds)
    if whole <= 0 or whole >= MINUTE_SECONDS:
        return
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        return
    meta = _metadata(lesson)
    # Keep the larger credit if a raced socket already banked more.
    if whole <= _credit_seconds(lesson):
        return
    meta["billing_credit_seconds"] = whole
    lesson.session_metadata = meta
    await db.flush()
    logger.info("live billing credit banked lesson=%s seconds=%s", lesson_id, whole)
