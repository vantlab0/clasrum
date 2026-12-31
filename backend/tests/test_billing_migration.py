"""Legacy Bachs customer migration: balances preserved exactly once."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.billing import catalog, migration, wallet
from app.config import Settings
from app.db.base import utcnow
from app.db.billing_models import BillingSubscription, BillingWallet
from app.db.models import Subscription as LegacySubscription
from app.db.models import SubscriptionDailyUsage
from app.db.session import session_scope


def _settings() -> Settings:
    return Settings(subscription_period_minutes=900)


async def test_backfill_preserves_remaining_subscription_and_wallet(
    seeded_student,
) -> None:
    now = utcnow()
    async with session_scope() as db:
        await wallet.ensure_wallet(db, seeded_student["id"])
        legacy = LegacySubscription(
            student_id=seeded_student["id"],
            bachs_subscription_id="sub_legacy_1",
            status="active",
            amount_usd_cents=2900,
            currency="USD",
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        )
        db.add(legacy)
        await db.flush()
        db.add(
            SubscriptionDailyUsage(
                student_id=seeded_student["id"],
                usage_date=now.date(),
                seconds_used=600,
            )
        )
        db.add(
            BillingSubscription(
                student_id=seeded_student["id"],
                provider="bachs",
                provider_subscription_id="sub_legacy_1",
                plan_code="legacy_unlimited",
                status="active",
                current_period_start=legacy.current_period_start,
                current_period_end=legacy.current_period_end,
                cancel_at_period_end=False,
                allowance_seconds=0,
                price_minor=2900,
                currency="USD",
                legacy_subscription_id=legacy.id,
                detail={},
            )
        )
        wallet_row = (
            await db.execute(
                select(BillingWallet).where(
                    BillingWallet.student_id == seeded_student["id"]
                )
            )
        ).scalar_one()
        wallet_row.legacy_usd_cents = 1299
        await db.flush()

    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        report = await migration.backfill_legacy_entitlements(db, _settings())
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    # 900 min pool - 10 min used = 890 min; 12.99 USD wallet buys hours at
    # current hour_single USD price ($2.99/hr => 15640s for $12.99).
    assert report["subscriptions_granted"] == 1
    assert report["wallet_seconds_granted"] == 15640
    assert summary.subscription_seconds == (900 * 60) - 600
    assert summary.prepaid_seconds == 15640

    # A second startup must not duplicate anything.
    async with session_scope() as db:
        second = await migration.backfill_legacy_entitlements(db, _settings())
        again = await wallet.wallet_summary(db, seeded_student["id"])
    assert second["subscriptions_granted"] == 0
    assert second["wallet_seconds_granted"] == 0
    assert again.subscription_seconds == summary.subscription_seconds
    assert again.prepaid_seconds == summary.prepaid_seconds
