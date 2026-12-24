"""Idempotent migration of existing Bachs customers and wallet balances.

The Alembic migration (0012) only copies rows verbatim. This service computes
what those rows are worth, because that depends on runtime settings and the
old per-day usage counters:

* an active legacy membership keeps its **remaining** period allowance
  (old monthly pool minus seconds already used in the current period),
* legacy wallet money is converted to tutoring seconds at the current
  single-hour USD list price (integer arithmetic) and kept as a migration lot;
  the original money columns stay on the wallet as an immutable record,
* everything is keyed by deterministic idempotency keys, so running this on
  every startup can never duplicate a balance.

It never deletes or edits a historical subscription/payment row.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import catalog, subscriptions as billing_subscriptions, wallet
from app.config import Settings
from app.db.billing_models import BillingSubscription, BillingWallet
from app.db.models import Subscription as LegacySubscription
from app.payments import subscriptions as legacy_subscriptions

logger = logging.getLogger(__name__)


async def backfill_legacy_entitlements(
    db: AsyncSession, settings: Settings
) -> dict[str, int]:
    """Grant legacy allowances/balances exactly once. Returns counters."""
    granted_subscriptions = 0
    granted_wallet_seconds = 0
    skipped_unusable = 0

    rows = (
        await db.execute(
            select(BillingSubscription).where(
                BillingSubscription.provider == "bachs",
                BillingSubscription.legacy_subscription_id.is_not(None),
                BillingSubscription.allowance_seconds == 0,
            )
        )
    ).scalars().all()
    limit_seconds = legacy_subscriptions.period_limit_seconds(settings)
    for row in rows:
        legacy = await db.get(LegacySubscription, row.legacy_subscription_id)
        if legacy is None:
            continue
        entitlement = legacy_subscriptions.check_entitlement(legacy, settings)
        if not entitlement.entitled:
            continue
        used = await legacy_subscriptions.seconds_used_in_period(
            db, legacy.student_id, legacy.current_period_start
        )
        remaining = max(0, limit_seconds - used)
        if remaining <= 0:
            continue
        period_start = legacy.current_period_start
        period_end = legacy.current_period_end
        result = await wallet.grant_seconds(
            db,
            row.student_id,
            remaining,
            source=wallet.SOURCE_SUBSCRIPTION,
            idempotency_key=(
                f"legacy:sub:{legacy.id}:"
                f"{period_start.isoformat() if period_start else 'open'}"
            ),
            subscription_id=row.id,
            period_start=period_start,
            period_end=period_end,
            detail={"migrated_from": "bachs_subscription", "legacy_plan": "unlimited"},
        )
        row.allowance_seconds = limit_seconds
        if period_start is not None:
            row.last_granted_period_start = period_start
        await db.flush()
        if result.applied:
            granted_subscriptions += 1
        logger.info(
            "legacy subscription backfilled student=%s remaining_seconds=%s",
            row.student_id, remaining,
        )

    # --- legacy wallet money -> tutoring seconds -------------------------
    hourly = await catalog.get_product_by_code(db, "hour_single")
    hourly_cents = 0
    if hourly is not None:
        price = await catalog.effective_price(
            db, hourly.id, currency="USD", region=catalog.REGION_US
        )
        hourly_cents = int(price.price_minor) if price is not None else 0
    wallets = (
        await db.execute(select(BillingWallet).where(BillingWallet.legacy_usd_cents > 0))
    ).scalars().all()
    for row in wallets:
        if hourly_cents <= 0:
            skipped_unusable += 1
            continue
        cents = int(row.legacy_usd_cents)
        seconds = (cents * 3600) // hourly_cents
        if seconds <= 0:
            continue
        result = await wallet.grant_seconds(
            db,
            row.student_id,
            seconds,
            source=wallet.SOURCE_MIGRATION,
            idempotency_key=f"legacy:wallet:{row.id}:usd:{cents}",
            detail={
                "migrated_from": "usd_wallet_cents",
                "usd_cents": cents,
                "hourly_price_cents": hourly_cents,
            },
        )
        if result.applied:
            granted_wallet_seconds += seconds
            logger.info(
                "legacy wallet converted student=%s usd_cents=%s seconds=%s",
                row.student_id, cents, seconds,
            )

    return {
        "subscriptions_granted": granted_subscriptions,
        "wallet_seconds_granted": granted_wallet_seconds,
        "skipped": skipped_unusable,
    }


async def sync_bachs_subscription(
    db: AsyncSession,
    legacy: LegacySubscription,
    settings: Settings,
    *,
    plan_code: str | None = None,
) -> BillingSubscription:
    """Mirror one Bachs subscription into the new provider-neutral row.

    ``plan_code`` is resolved from the Bachs product mapping for new-catalog
    memberships; existing customers without a mapping stay on
    ``legacy_unlimited`` so their remaining pool is preserved.
    """
    row = await billing_subscriptions.get_by_provider_id(
        db, "bachs", legacy.bachs_subscription_id
    )
    entitled = legacy_subscriptions.check_entitlement(legacy, settings).entitled
    status = (
        billing_subscriptions.STATUS_ACTIVE
        if entitled
        else billing_subscriptions.STATUS_EXPIRED
        if (legacy.status or "").lower() not in {"past_due", "canceled", "paused"}
        else (legacy.status or "").lower()
    )
    resolved_plan = plan_code or "legacy_unlimited"
    product = await catalog.get_product_by_code(db, resolved_plan)
    allowance = (
        int(product.allowance_seconds)
        if product is not None
        else legacy_subscriptions.period_limit_seconds(settings)
    )
    return await billing_subscriptions.upsert_subscription(
        db,
        provider="bachs",
        provider_subscription_id=legacy.bachs_subscription_id,
        student_id=legacy.student_id,
        plan_code=resolved_plan,
        status=status,
        current_period_start=legacy.current_period_start,
        current_period_end=legacy.current_period_end,
        cancel_at_period_end=bool(legacy.cancel_at_period_end),
        price_minor=int(legacy.amount_usd_cents or 0),
        currency=legacy.currency or "USD",
        allowance_seconds=allowance,
        detail={"legacy_subscription_id": legacy.id},
    )


async def on_bachs_period_paid(
    db: AsyncSession,
    legacy: LegacySubscription,
    settings: Settings,
    *,
    period_start,
    period_end,
    plan_code: str | None = None,
) -> None:
    """A verified Bachs renewal: grant the new period allowance exactly once."""
    row = await sync_bachs_subscription(db, legacy, settings, plan_code=plan_code)
    if period_start is not None:
        row.current_period_start = period_start
    if period_end is not None:
        row.current_period_end = period_end
    row.status = billing_subscriptions.STATUS_ACTIVE
    await db.flush()
    await billing_subscriptions.grant_period_allowance(
        db, row, period_start=period_start or row.current_period_start,
        period_end=period_end or row.current_period_end,
    )


__all__ = [
    "backfill_legacy_entitlements",
    "on_bachs_period_paid",
    "sync_bachs_subscription",
]
