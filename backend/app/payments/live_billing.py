"""Subscription live-tutorial gating (server-authoritative).

Model: Clasrum Unlimited subscribers get ``subscription_daily_minutes``
(30) of live tutoring per UTC day. Minutes are **prepaid**: starting (or
resuming) a live session consumes the next minute up front; the realtime
hub ticks every 60s and consumes the following minute. When there is no
entitled subscription, or today's allowance is spent, the hub ends the
lesson and the client shows the subscription sheet — the student never
consumes unentitled time.

Disconnecting mid-minute banks the unused seconds as
``billing_credit_seconds`` in the lesson metadata (and returns them to
today's allowance when that minute was prepaid today); the next session
first consumes that credit before consuming a new minute.

When subscriptions are not configured/enabled (``payments_ready`` False,
e.g. local development) every decision is ``enabled=False, allowed=True``
and lessons are free, exactly as before subscriptions existed.

All functions take an already-open session and flush only — committing is
the caller's transaction boundary (the hub uses ``session_scope``).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Lesson
from app.payments import subscriptions

logger = logging.getLogger(__name__)

MINUTE_SECONDS = 60


@dataclass
class BillingDecision:
    enabled: bool
    allowed: bool
    credit_seconds: int = 0
    minute_index: int | None = None
    billed_minutes: int = 0
    # ok | no_subscription | subscription_expired | daily_limit
    reason: str = ""
    subscription_status: str = "none"
    daily_limit_minutes: int = 0
    daily_seconds_used: int = 0
    daily_seconds_remaining: int = 0
    period_end: datetime | None = None
    cancel_at_period_end: bool = False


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


def _daily_fields(settings: Settings, used: int) -> dict:
    limit = subscriptions.daily_limit_seconds(settings)
    return {
        "daily_limit_minutes": max(0, int(settings.subscription_daily_minutes or 0)),
        "daily_seconds_used": int(used),
        "daily_seconds_remaining": max(0, limit - int(used)),
    }


async def _decision(
    db: AsyncSession,
    student_id: str,
    lesson: Lesson,
    settings: Settings,
    *,
    allowed: bool,
    reason: str,
    entitlement: subscriptions.Entitlement,
    credit_seconds: int = 0,
    minute_index: int | None = None,
) -> BillingDecision:
    used = await subscriptions.seconds_used_today(db, student_id)
    sub = entitlement.subscription
    return BillingDecision(
        enabled=True,
        allowed=allowed,
        credit_seconds=credit_seconds,
        minute_index=minute_index,
        billed_minutes=_billed_minutes(lesson),
        reason=reason,
        subscription_status=(sub.status.lower() if sub and sub.status else "none"),
        period_end=subscriptions._as_aware(sub.current_period_end) if sub else None,
        cancel_at_period_end=bool(sub.cancel_at_period_end) if sub else False,
        **_daily_fields(settings, used),
    )


async def begin_live_billing(
    db: AsyncSession, student_id: str, lesson_id: str, settings: Settings
) -> BillingDecision:
    """Gate a live session start: consume banked credit or the next minute."""
    if not settings.payments_ready:
        return BillingDecision(enabled=False, allowed=True)

    lesson = await db.get(Lesson, lesson_id)
    sub = await subscriptions.get_subscription(db, student_id)
    entitlement = subscriptions.check_entitlement(sub, settings)
    if lesson is None:
        return BillingDecision(
            enabled=True,
            allowed=False,
            reason="no_subscription",
            subscription_status=(sub.status.lower() if sub and sub.status else "none"),
        )
    if not entitlement.entitled:
        logger.info(
            "live billing denied (no entitlement) lesson=%s reason=%s",
            lesson_id, entitlement.reason,
        )
        return await _decision(
            db, student_id, lesson, settings,
            allowed=False, reason=entitlement.reason, entitlement=entitlement,
        )

    credit = _credit_seconds(lesson)
    billed = _billed_minutes(lesson)
    if credit > 0:
        meta = _metadata(lesson)
        meta["billing_credit_seconds"] = 0
        lesson.session_metadata = meta
        await db.flush()
        logger.info(
            "live billing resumes with credit lesson=%s seconds=%s billed=%s",
            lesson_id, credit, billed,
        )
        return await _decision(
            db, student_id, lesson, settings,
            allowed=True, reason="ok", entitlement=entitlement,
            credit_seconds=credit,
            minute_index=billed if billed > 0 else None,
        )

    return await _consume_next_minute(
        db, student_id, lesson, settings, entitlement=entitlement
    )


async def charge_next_minute(
    db: AsyncSession, student_id: str, lesson_id: str, settings: Settings
) -> BillingDecision:
    """Consume the next prepaid minute at a tick boundary (no credit path)."""
    if not settings.payments_ready:
        return BillingDecision(enabled=False, allowed=True)
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        return BillingDecision(enabled=True, allowed=False, reason="no_subscription")
    sub = await subscriptions.get_subscription(db, student_id)
    entitlement = subscriptions.check_entitlement(sub, settings)
    if not entitlement.entitled:
        return await _decision(
            db, student_id, lesson, settings,
            allowed=False, reason=entitlement.reason, entitlement=entitlement,
        )
    return await _consume_next_minute(
        db, student_id, lesson, settings, entitlement=entitlement
    )


async def _consume_next_minute(
    db: AsyncSession,
    student_id: str,
    lesson: Lesson,
    settings: Settings,
    *,
    entitlement: subscriptions.Entitlement,
) -> BillingDecision:
    limit = subscriptions.daily_limit_seconds(settings)
    used_after = await subscriptions.try_consume_minute(db, student_id, limit)
    if used_after is None:
        logger.info(
            "live billing daily limit reached lesson=%s student=%s",
            lesson.id, student_id,
        )
        return await _decision(
            db, student_id, lesson, settings,
            allowed=False, reason="daily_limit", entitlement=entitlement,
        )
    billed = _billed_minutes(lesson) + 1
    meta = _metadata(lesson)
    meta["billing_minutes"] = billed
    meta["billing_credit_seconds"] = 0
    meta["billing_provider"] = "subscription"
    lesson.session_metadata = meta
    await db.flush()
    return await _decision(
        db, student_id, lesson, settings,
        allowed=True, reason="ok", entitlement=entitlement,
        minute_index=billed,
    )


async def store_billing_credit(
    db: AsyncSession,
    lesson_id: str,
    seconds: float,
    *,
    student_id: str | None = None,
    release_seconds: int = 0,
) -> None:
    """Bank the unused remainder of a prepaid minute for the next session.

    ``release_seconds`` returns those seconds to today's subscription
    allowance — only for minutes prepaid from today's allowance in this
    stint (the hub passes 0 for credit-funded stints to avoid releasing
    the same seconds twice).
    """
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
    if student_id is not None and release_seconds > 0:
        await subscriptions.release_seconds(
            db, student_id, min(release_seconds, whole)
        )
    logger.info("live billing credit banked lesson=%s seconds=%s", lesson_id, whole)
