"""Subscription service (Bachs card memberships) — legacy + catalog bridge.

Supports the legacy $29/month plan (900 minutes/month, configurable) and
catalog-driven membership plans mapped to Bachs products. The monthly pool
is enforced server-side and resets on renewal.
Access is granted/revoked exclusively from Bachs
``customer.subscription.*`` / ``invoice.paid`` webhooks (the subscription
object is saved whole on every event); the checkout redirect is never
trusted. Daily allowance is accounted in whole prepaid minutes by
``payments.live_billing`` on top of the helpers here.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.contracts import dtos
from app.core import errors
from app.db import repositories
from app.db.base import utcnow
from app.db.models import (
    BachsWebhookEvent,
    KvConfig,
    Subscription,
    SubscriptionDailyUsage,
    User,
)
from app.payments.bachs_client import BachsClient, BachsError
from app.payments.money import (
    format_usd_cents,
    parse_usd_to_cents,
    subscription_price_cents,
)

logger = logging.getLogger(__name__)

PRODUCT_KV_KEY = "bachs_subscription_product_id"
PRODUCT_IDEMPOTENCY_KEY = "clasrum-subscription-usd-monthly-v1"
#: One Bachs recurring product per new-catalog membership plan and currency.
PLAN_PRODUCT_KV_PREFIX = "bachs_plan_product_"


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _as_aware(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return _as_aware(parsed)


# ---------------------------------------------------------------------------
# reads / entitlement
# ---------------------------------------------------------------------------


async def get_subscription(
    db: AsyncSession, student_id: str
) -> Subscription | None:
    return (
        await db.execute(
            select(Subscription).where(Subscription.student_id == student_id)
        )
    ).scalar_one_or_none()


@dataclass
class Entitlement:
    subscription: Subscription | None
    entitled: bool
    # ok | no_subscription | subscription_expired
    reason: str


def check_entitlement(
    sub: Subscription | None, settings: Settings, *, now: datetime | None = None
) -> Entitlement:
    """Access follows Bachs status (docs: active/trialing yes; past_due is
    the merchant's choice — we keep access through the retry window;
    unpaid/canceled/paused no)."""
    now = now or utcnow()
    if sub is None:
        return Entitlement(None, False, "no_subscription")
    status = (sub.status or "").lower()
    period_end = _as_aware(sub.current_period_end)
    if status in {"active", "trialing"}:
        if period_end is None or period_end > now:
            return Entitlement(sub, True, "ok")
        return Entitlement(sub, False, "subscription_expired")
    if status == "past_due":
        grace_base = period_end or now
        grace_end = grace_base + timedelta(
            days=max(0, int(settings.subscription_past_due_grace_days or 0))
        )
        if now <= grace_end:
            return Entitlement(sub, True, "ok")
        return Entitlement(sub, False, "subscription_expired")
    return Entitlement(sub, False, "subscription_expired")


# ---------------------------------------------------------------------------
# period allowance accounting (whole prepaid minutes)
#
# Usage is stored as per-day counters (subscription_daily_usage rows) and
# summed over the current billing period: minutes spent on any day draw
# from the same monthly pool, which resets when Bachs starts a new
# period (rows before the new current_period_start stop counting).
# ---------------------------------------------------------------------------


def period_limit_seconds(settings: Settings) -> int:
    try:
        minutes = int(settings.subscription_period_minutes or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, minutes) * 60


async def _usage_row(
    db: AsyncSession, student_id: str, usage_date: date, *, create: bool
) -> SubscriptionDailyUsage | None:
    row = (
        await db.execute(
            select(SubscriptionDailyUsage).where(
                SubscriptionDailyUsage.student_id == student_id,
                SubscriptionDailyUsage.usage_date == usage_date,
            )
        )
    ).scalar_one_or_none()
    if row is None and create:
        row = SubscriptionDailyUsage(
            student_id=student_id, usage_date=usage_date, seconds_used=0
        )
        db.add(row)
        await db.flush()
    return row


async def seconds_used_in_period(
    db: AsyncSession,
    student_id: str,
    period_start: datetime | None,
    *,
    period_end: datetime | None = None,
) -> int:
    """Seconds consumed since the current period started (all days)."""
    from sqlalchemy import func

    start_date = _as_aware(period_start).date() if period_start else date.min
    stmt = (
        select(func.coalesce(func.sum(SubscriptionDailyUsage.seconds_used), 0))
        .where(
            SubscriptionDailyUsage.student_id == student_id,
            SubscriptionDailyUsage.usage_date >= start_date,
        )
    )
    total = (await db.execute(stmt)).scalar_one()
    return int(total or 0)


async def try_consume_minute(
    db: AsyncSession,
    student_id: str,
    limit_seconds: int,
    *,
    period_start: datetime | None = None,
) -> int | None:
    """Consume one prepaid minute from the current period's pool.

    Returns the new period-used total (seconds), or None when the monthly
    pool cannot cover another minute. The minute is booked on today's
    per-day counter row; the pool check sums every day since the period
    started, so usage carries across days until renewal.
    """
    if limit_seconds < 60:
        return None
    await _usage_row(db, student_id, utcnow().date(), create=True)
    used = await seconds_used_in_period(db, student_id, period_start)
    if used + 60 > limit_seconds:
        return None
    await db.execute(
        update(SubscriptionDailyUsage)
        .where(
            SubscriptionDailyUsage.student_id == student_id,
            SubscriptionDailyUsage.usage_date == utcnow().date(),
        )
        .values(
            seconds_used=SubscriptionDailyUsage.seconds_used + 60,
            updated_at=utcnow(),
        )
    )
    await db.flush()
    return used + 60


async def release_seconds(
    db: AsyncSession, student_id: str, seconds: int, *, on: date | None = None
) -> None:
    """Return unused prepaid seconds to the current period pool (floored at 0)."""
    if seconds <= 0:
        return
    row = await _usage_row(db, student_id, on or utcnow().date(), create=False)
    if row is None:
        return
    row.seconds_used = max(0, int(row.seconds_used or 0) - int(seconds))
    await db.flush()


# ---------------------------------------------------------------------------
# Bachs product + checkout + cancel
# ---------------------------------------------------------------------------


async def ensure_product_id(
    db: AsyncSession,
    settings: Settings,
    *,
    client: BachsClient | None = None,
) -> str:
    """Resolve the recurring product id: env override, then the persisted
    kv value, then create the product once (idempotency-keyed)."""
    configured = (settings.bachs_subscription_product_id or "").strip()
    if configured:
        return configured
    row = (
        await db.execute(select(KvConfig).where(KvConfig.key == PRODUCT_KV_KEY))
    ).scalar_one_or_none()
    if row is not None and row.value.strip():
        return row.value.strip()
    bach = client or BachsClient(settings)
    created = await bach.create_subscription_product(
        name="MingBai Tutoring Membership",
        amount_decimal=format_usd_cents(subscription_price_cents(settings)),
        currency="USD",
        idempotency_key=PRODUCT_IDEMPOTENCY_KEY,
    )
    product_id = str(created.get("id") or created.get("product_id") or "").strip()
    if not product_id:
        raise BachsError("Bachs product creation returned no product id")
    if row is None:
        row = KvConfig(key=PRODUCT_KV_KEY, value=product_id)
        db.add(row)
    else:
        row.value = product_id
    await db.flush()
    logger.info("created Bachs subscription product %s", product_id)
    return product_id


async def ensure_plan_product_id(
    db: AsyncSession,
    settings: Settings,
    *,
    plan_code: str,
    amount_cents: int,
    currency: str = "USD",
    client: BachsClient | None = None,
) -> str:
    """Resolve (or create once) the Bachs recurring product for a plan.

    The mapping lives in ``kv_configs`` so the same plan always reuses its
    product and a webhook can map the Bachs product back to the plan.
    """
    currency = (currency or "USD").upper()
    key = f"{PLAN_PRODUCT_KV_PREFIX}{plan_code}_{currency.lower()}"
    row = (
        await db.execute(select(KvConfig).where(KvConfig.key == key))
    ).scalar_one_or_none()
    if row is not None and row.value.strip():
        return row.value.strip()
    if amount_cents <= 0:
        raise BachsError("the membership has no price configured")
    bach = client or BachsClient(settings)
    created = await bach.create_subscription_product(
        name=f"MingBai {plan_code.title()} membership",
        amount_decimal=format_usd_cents(amount_cents),
        currency=currency,
        idempotency_key=f"mingbai-plan-{plan_code}-{currency.lower()}-v1",
    )
    product_id = str(created.get("id") or created.get("product_id") or "").strip()
    if not product_id:
        raise BachsError("Bachs product creation returned no product id")
    if row is None:
        db.add(KvConfig(key=key, value=product_id))
    else:
        row.value = product_id
    await db.flush()
    logger.info("created Bachs product %s for plan %s", product_id, plan_code)
    return product_id


async def plan_code_for_bachs_product(
    db: AsyncSession, product_id: str | None
) -> str | None:
    """Reverse the plan-product mapping for a verified Bachs webhook."""
    if not product_id:
        return None
    rows = (
        await db.execute(
            select(KvConfig).where(KvConfig.key.like(f"{PLAN_PRODUCT_KV_PREFIX}%"))
        )
    ).scalars()
    for row in rows:
        if (row.value or "").strip() == product_id:
            suffix = row.key[len(PLAN_PRODUCT_KV_PREFIX):]
            plan, _, _currency = suffix.rpartition("_")
            return plan or None
    return None


async def create_checkout(
    db: AsyncSession,
    student: User,
    *,
    plan_code: str = "legacy_unlimited",
    amount_cents: int | None = None,
    currency: str = "USD",
    settings: Settings | None = None,
    client: BachsClient | None = None,
) -> dict[str, Any]:
    """Start (or restart) a Bachs membership checkout.

    ``legacy_unlimited`` keeps the original single product; every new-catalog
    membership resolves its own Bachs product so the webhook can mirror the
    right plan and allowance.
    """
    settings = settings or get_settings()
    existing = await get_subscription(db, student.id)
    if check_entitlement(existing, settings).entitled:
        raise errors.conflict("You already have an active subscription.")
    bach = client or BachsClient(settings)
    reference = f"clasrum-sub-{uuid.uuid4().hex}"
    try:
        if plan_code == "legacy_unlimited":
            product_id = await ensure_product_id(db, settings, client=bach)
        else:
            product_id = await ensure_plan_product_id(
                db,
                settings,
                plan_code=plan_code,
                amount_cents=int(amount_cents or 0),
                currency=currency,
                client=bach,
            )
        checkout = await bach.create_subscription_checkout(
            product_id=product_id,
            reference=reference,
            customer_email=student.email,
            customer_name=student.display_name,
            student_id=student.id,
            plan_code=plan_code,
            success_url=settings.bachs_checkout_success_url.strip() or None,
            cancel_url=settings.bachs_checkout_cancel_url.strip() or None,
            idempotency_key=reference,
        )
    except BachsError as exc:
        logger.warning("subscription checkout failed for student %s: %s", student.id, exc)
        raise errors.payments_unavailable(
            "Could not start the subscription checkout. Please try again.",
            details={"retryable": True},
        ) from exc
    await db.flush()
    return {
        "checkout_id": checkout.get("checkout_id"),
        "checkout_url": checkout.get("checkout_url"),
        "reference": reference,
    }


async def cancel_for_student(
    db: AsyncSession,
    student: User,
    *,
    settings: Settings | None = None,
    client: BachsClient | None = None,
) -> Subscription:
    """Cancel at period end via Bachs; access continues until period end."""
    settings = settings or get_settings()
    sub = await get_subscription(db, student.id)
    if sub is None or (sub.status or "").lower() == "canceled":
        raise errors.not_found("No active subscription found")
    if sub.cancel_at_period_end:
        return sub
    bach = client or BachsClient(settings)
    try:
        response = await bach.cancel_subscription(
            subscription_id=sub.bachs_subscription_id,
            reason="Customer requested via MingBai app",
        )
    except BachsError as exc:
        logger.warning("subscription cancel failed for student %s: %s", student.id, exc)
        raise errors.payments_unavailable(
            "Could not cancel the subscription. Please try again.",
            details={"retryable": True},
        ) from exc
    if isinstance(response, dict) and response:
        _apply_subscription_fields(sub, response)
    else:
        sub.cancel_at_period_end = True
    await db.flush()
    return sub


# ---------------------------------------------------------------------------
# Bachs webhook processing (signature already verified by the router)
# ---------------------------------------------------------------------------

_SUBSCRIPTION_EVENT_TYPES = {
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
}


async def process_bachs_event(db: AsyncSession, event: dict[str, Any]) -> str:
    """Apply one verified Bachs event. Returns a short outcome string.

    Safe to replay: deliveries are deduplicated on the event ``id`` and
    subscription upserts save the whole object, so replays converge.
    """
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}

    if not event_id:
        logger.warning("Bachs event without id ignored type=%s", event_type)
        return "ignored"

    existing = (
        await db.execute(
            select(BachsWebhookEvent).where(BachsWebhookEvent.event_id == event_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return "duplicate"

    record = BachsWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        bachs_charge_id=data.get("charge_id") if isinstance(data.get("charge_id"), str) else None,
        bachs_checkout_id=data.get("checkout_id") if isinstance(data.get("checkout_id"), str) else None,
        reference=data.get("reference") if isinstance(data.get("reference"), str) else None,
        processed=False,
        payload=event,
    )
    db.add(record)
    await db.flush()

    outcome = "ignored"
    if event_type in _SUBSCRIPTION_EVENT_TYPES:
        outcome = await _apply_subscription_event(db, data)
    elif event_type == "invoice.paid":
        outcome = await _apply_invoice_paid(db, data)
    record.processed = True
    await db.flush()
    return outcome


def _apply_subscription_fields(sub: Subscription, data: dict[str, Any]) -> None:
    customer = data.get("customer") if isinstance(data.get("customer"), dict) else {}
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    sub_id = data.get("subscription_id") or data.get("id")
    if isinstance(sub_id, str) and sub_id:
        sub.bachs_subscription_id = sub_id
    customer_id = customer.get("customer_id") or data.get("customer_id")
    if isinstance(customer_id, str) and customer_id:
        sub.bachs_customer_id = customer_id
    product_id = data.get("product_id") or product.get("id")
    if isinstance(product_id, str) and product_id:
        sub.bachs_product_id = product_id
    status = data.get("status")
    if isinstance(status, str) and status:
        sub.status = status.lower()
    amount = data.get("amount")
    if amount is not None:
        try:
            sub.amount_usd_cents = parse_usd_to_cents(amount)
        except (TypeError, ValueError):
            pass
    currency = data.get("currency")
    if isinstance(currency, str) and currency:
        sub.currency = currency.upper()
    for field, key in (
        ("current_period_start", "current_period_start"),
        ("current_period_end", "current_period_end"),
        ("next_billed_at", "next_billed_at"),
        ("trial_end", "trial_end"),
        ("canceled_at", "canceled_at"),
    ):
        parsed = _parse_dt(data.get(key))
        if parsed is not None:
            setattr(sub, field, parsed)
    if isinstance(data.get("cancel_at_period_end"), bool):
        sub.cancel_at_period_end = data["cancel_at_period_end"]
    email = customer.get("email")
    sub.detail = {
        "last_status": sub.status,
        **({"customer_email": email} if isinstance(email, str) else {}),
    }


async def _apply_subscription_event(db: AsyncSession, data: dict[str, Any]) -> str:
    sub_id = data.get("subscription_id") or data.get("id")
    if not isinstance(sub_id, str) or not sub_id:
        logger.warning("subscription event without subscription id")
        return "unmatched"

    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    student_id = metadata.get("student_id") if isinstance(metadata.get("student_id"), str) else None

    by_bachs = (
        await db.execute(
            select(Subscription).where(Subscription.bachs_subscription_id == sub_id)
        )
    ).scalar_one_or_none()

    if student_id:
        user = await db.get(User, student_id)
        if user is None:
            student_id = None
    if not student_id and by_bachs is not None:
        student_id = by_bachs.student_id
    if not student_id:
        customer = data.get("customer") if isinstance(data.get("customer"), dict) else {}
        email = customer.get("email")
        if isinstance(email, str) and email.strip():
            user = await repositories.get_user_by_email(db, email.strip())
            if user is not None:
                student_id = user.id
    if not student_id:
        logger.warning("subscription event %s could not be matched to a student", sub_id)
        return "unmatched"

    row = await get_subscription(db, student_id) or by_bachs
    if row is None:
        row = Subscription(student_id=student_id, bachs_subscription_id=sub_id, status="none")
        db.add(row)
    elif row.student_id != student_id:
        row.student_id = student_id
    _apply_subscription_fields(row, data)
    await db.flush()
    try:
        from app.billing import migration as billing_migration

        await billing_migration.sync_bachs_subscription(
            db,
            row,
            get_settings(),
            plan_code=await plan_code_for_bachs_product(db, row.bachs_product_id),
        )
    except Exception:  # pragma: no cover - legacy mirror must not break webhooks
        logger.warning("billing subscription mirror failed", exc_info=True)
    return f"subscription_{row.status}"


async def _apply_invoice_paid(db: AsyncSession, data: dict[str, Any]) -> str:
    """A paid invoice extends the period (renewal) or ends past_due recovery."""
    sub_ref = data.get("subscription") if isinstance(data.get("subscription"), dict) else {}
    sub_id = sub_ref.get("subscription_id") or data.get("subscription_id")
    if not isinstance(sub_id, str) or not sub_id:
        return "ignored"
    row = (
        await db.execute(
            select(Subscription).where(Subscription.bachs_subscription_id == sub_id)
        )
    ).scalar_one_or_none()
    if row is None:
        logger.warning("invoice.paid for unknown subscription %s", sub_id)
        return "unmatched"
    parsed_start = _parse_dt(data.get("period_start"))
    if parsed_start is not None:
        row.current_period_start = parsed_start
    parsed_end = _parse_dt(data.get("period_end"))
    if parsed_end is not None:
        row.current_period_end = parsed_end
    total = data.get("total")
    if total is not None:
        try:
            row.amount_usd_cents = parse_usd_to_cents(total)
        except (TypeError, ValueError):
            pass
    if (row.status or "").lower() == "past_due":
        row.status = "active"
        row.cancel_at_period_end = False
    await db.flush()
    try:
        from app.billing import migration as billing_migration

        await billing_migration.on_bachs_period_paid(
            db,
            row,
            get_settings(),
            period_start=parsed_start,
            period_end=parsed_end,
            plan_code=await plan_code_for_bachs_product(db, row.bachs_product_id),
        )
    except Exception:  # pragma: no cover - legacy invoice must not fail on new mirror
        logger.warning("billing allowance grant from Bachs failed", exc_info=True)
    return "renewed"


# ---------------------------------------------------------------------------
# DTO builders
# ---------------------------------------------------------------------------


async def overview_dto(
    db: AsyncSession, student: User, settings: Settings
) -> dtos.SubscriptionOverview:
    sub = await get_subscription(db, student.id)
    entitlement = check_entitlement(sub, settings)
    limit_seconds = period_limit_seconds(settings)
    used = await seconds_used_in_period(
        db, student.id, sub.current_period_start if sub else None
    )
    price_cents = subscription_price_cents(settings)
    return dtos.SubscriptionOverview(
        status=(sub.status.lower() if sub and sub.status else "none"),
        entitled=entitlement.entitled,
        price_usd=format_usd_cents(price_cents),
        price_usd_cents=price_cents,
        period_minutes_limit=max(0, int(settings.subscription_period_minutes or 0)),
        period_seconds_limit=limit_seconds,
        period_seconds_used=used,
        period_minutes_remaining=max(0, (limit_seconds - used) // 60),
        current_period_start=_as_aware(sub.current_period_start) if sub else None,
        current_period_end=_as_aware(sub.current_period_end) if sub else None,
        next_billed_at=_as_aware(sub.next_billed_at) if sub else None,
        cancel_at_period_end=bool(sub.cancel_at_period_end) if sub else False,
        payments_enabled=settings.payments_ready,
        configured=settings.bachs_configured,
    )
