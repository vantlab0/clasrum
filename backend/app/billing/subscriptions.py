"""Provider-independent membership lifecycle and allowance grants.

A membership grants a fixed number of tutoring seconds per successful billing
period. The grant is keyed by the period start, so a duplicate renewal webhook
can never grant twice; a failed payment grants nothing; unused allowance does
not roll over (the lot expires at period end). Prepaid credits are separate
lots and survive cancellation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import catalog, wallet
from app.db.base import utcnow
from app.db.billing_models import BillingSubscription

logger = logging.getLogger(__name__)

STATUS_ACTIVE = "active"
STATUS_TRIALING = "trialing"
STATUS_PAST_DUE = "past_due"
STATUS_CANCELED = "canceled"
STATUS_PAUSED = "paused"
STATUS_EXPIRED = "expired"
STATUS_INCOMPLETE = "incomplete"

ENTITLED_STATUSES = frozenset({STATUS_ACTIVE, STATUS_TRIALING, STATUS_PAST_DUE})
TERMINAL_STATUSES = frozenset({STATUS_CANCELED, STATUS_PAUSED, STATUS_EXPIRED})


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@dataclass
class SubscriptionSummary:
    id: str
    plan_code: str
    status: str
    provider: str
    entitled: bool
    allowance_seconds: int
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    price_minor: int
    currency: str


def is_entitled(sub: BillingSubscription | None, now: datetime | None = None) -> bool:
    if sub is None:
        return False
    now = now or utcnow()
    status = (sub.status or "").lower()
    if status not in ENTITLED_STATUSES:
        return False
    period_end = _as_aware(sub.current_period_end)
    if status in {STATUS_ACTIVE, STATUS_TRIALING} and period_end is not None and period_end <= now:
        # A renewal webhook has not arrived yet: the paid period is over.
        return False
    return True


async def get_for_student(
    db: AsyncSession, student_id: str
) -> BillingSubscription | None:
    return (
        await db.execute(
            select(BillingSubscription)
            .where(
                BillingSubscription.student_id == student_id,
                BillingSubscription.status.not_in(tuple(TERMINAL_STATUSES)),
            )
            .order_by(BillingSubscription.created_at.desc())
        )
    ).scalars().first()


async def get_by_provider_id(
    db: AsyncSession, provider: str, provider_subscription_id: str
) -> BillingSubscription | None:
    return (
        await db.execute(
            select(BillingSubscription).where(
                BillingSubscription.provider == provider,
                BillingSubscription.provider_subscription_id == provider_subscription_id,
            )
        )
    ).scalar_one_or_none()


async def upsert_subscription(
    db: AsyncSession,
    *,
    provider: str,
    provider_subscription_id: str,
    student_id: str,
    plan_code: str,
    status: str,
    current_period_start: datetime | None = None,
    current_period_end: datetime | None = None,
    cancel_at_period_end: bool = False,
    price_minor: int = 0,
    currency: str = "USD",
    allowance_seconds: int | None = None,
    detail: dict[str, Any] | None = None,
) -> BillingSubscription:
    row = await get_by_provider_id(db, provider, provider_subscription_id)
    if row is None:
        row = BillingSubscription(
            student_id=student_id,
            provider=provider,
            provider_subscription_id=provider_subscription_id,
            plan_code=plan_code,
            status=status.lower(),
            allowance_seconds=0,
        )
        db.add(row)
    row.student_id = student_id
    row.plan_code = plan_code
    row.status = status.lower()
    if current_period_start is not None:
        row.current_period_start = _as_aware(current_period_start)
    if current_period_end is not None:
        row.current_period_end = _as_aware(current_period_end)
    row.cancel_at_period_end = bool(cancel_at_period_end)
    if price_minor:
        row.price_minor = int(price_minor)
    if currency:
        row.currency = currency.upper()
    row.detail = {**(row.detail or {}), **(detail or {})}
    if allowance_seconds is not None:
        row.allowance_seconds = int(allowance_seconds)
    elif not row.allowance_seconds:
        product = await catalog.get_product_by_code(db, plan_code)
        if product is not None:
            row.allowance_seconds = int(product.allowance_seconds)
    await db.flush()
    return row


async def grant_period_allowance(
    db: AsyncSession,
    sub: BillingSubscription,
    *,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
) -> wallet.GrantResult:
    """Grant this period's allowance exactly once (idempotent by period start).

    Call only after a *verified* successful payment/renewal. A duplicate webhook
    returns ``applied=False``; a failed payment must not call this at all.
    """
    start = _as_aware(period_start or sub.current_period_start)
    end = _as_aware(period_end or sub.current_period_end)
    if start is None:
        # Without a period anchor there is no exactly-once key; use the end
        # date if present, otherwise refuse rather than risk a double grant.
        if end is None:
            logger.warning("allowance grant skipped: no period for sub=%s", sub.id)
            return wallet.GrantResult(applied=False)
        start = end
    if sub.last_granted_period_start is not None and _as_aware(
        sub.last_granted_period_start
    ) >= start:
        return wallet.GrantResult(applied=False)

    if not is_entitled(sub) and (sub.status or "").lower() not in {
        STATUS_PAST_DUE,
        STATUS_ACTIVE,
        STATUS_TRIALING,
    }:
        return wallet.GrantResult(applied=False)

    seconds = int(sub.allowance_seconds or 0)
    if seconds <= 0:
        product = await catalog.get_product_by_code(db, sub.plan_code)
        seconds = int(product.allowance_seconds) if product is not None else 0
    if seconds <= 0:
        return wallet.GrantResult(applied=False)

    result = await wallet.grant_seconds(
        db,
        sub.student_id,
        seconds,
        source=wallet.SOURCE_SUBSCRIPTION,
        idempotency_key=f"suballowance:{sub.id}:{start.isoformat()}",
        subscription_id=sub.id,
        period_start=start,
        period_end=end,
        detail={"plan_code": sub.plan_code, "provider": sub.provider},
    )
    if result.applied:
        sub.last_granted_period_start = start
        sub.allowance_seconds = seconds
        await db.flush()
    return result


async def apply_renewal(
    db: AsyncSession,
    sub: BillingSubscription,
    *,
    period_start: datetime,
    period_end: datetime,
) -> wallet.GrantResult:
    """A verified successful renewal: move the period and grant once."""
    sub.current_period_start = _as_aware(period_start)
    sub.current_period_end = _as_aware(period_end)
    if (sub.status or "").lower() in {STATUS_PAST_DUE, STATUS_INCOMPLETE}:
        sub.status = STATUS_ACTIVE
    sub.cancel_at_period_end = False
    await db.flush()
    return await grant_period_allowance(db, sub, period_start=period_start, period_end=period_end)


async def mark_status(
    db: AsyncSession, sub: BillingSubscription, status: str
) -> BillingSubscription:
    sub.status = status.lower()
    if status.lower() in TERMINAL_STATUSES:
        sub.cancel_at_period_end = False
    await db.flush()
    return sub


async def summary(
    db: AsyncSession, student_id: str
) -> SubscriptionSummary | None:
    sub = await get_for_student(db, student_id)
    if sub is None:
        return None
    return SubscriptionSummary(
        id=sub.id,
        plan_code=sub.plan_code,
        status=sub.status,
        provider=sub.provider,
        entitled=is_entitled(sub),
        allowance_seconds=int(sub.allowance_seconds or 0),
        current_period_start=_as_aware(sub.current_period_start),
        current_period_end=_as_aware(sub.current_period_end),
        cancel_at_period_end=bool(sub.cancel_at_period_end),
        price_minor=int(sub.price_minor or 0),
        currency=sub.currency,
    )


async def create_checkout(
    db: AsyncSession,
    student: Any,
    *,
    plan_code: str = "legacy_unlimited",
    amount_cents: int | None = None,
    currency: str = "USD",
    settings: Any = None,
    client: Any = None,
) -> dict[str, Any]:
    """Delegate Bachs checkout to the legacy provider subscription service."""
    from app.payments import subscriptions as bachs_subscriptions

    return await bachs_subscriptions.create_checkout(
        db,
        student,
        plan_code=plan_code,
        amount_cents=amount_cents,
        currency=currency,
        settings=settings,
        client=client,
    )


__all__ = [
    "ENTITLED_STATUSES",
    "STATUS_ACTIVE",
    "STATUS_CANCELED",
    "STATUS_EXPIRED",
    "STATUS_PAST_DUE",
    "STATUS_PAUSED",
    "STATUS_TRIALING",
    "SubscriptionSummary",
    "apply_renewal",
    "create_checkout",
    "get_by_provider_id",
    "get_for_student",
    "grant_period_allowance",
    "is_entitled",
    "mark_status",
    "summary",
    "upsert_subscription",
]
