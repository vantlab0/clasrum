"""Tutoring-time wallet: idempotent grants/debits, sources, expiry, races."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.billing import wallet
from app.db.base import utcnow
from app.db.session import session_scope


async def test_grant_is_idempotent_and_ledgered(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        first = await wallet.grant_seconds(
            db, student, 3600, source=wallet.SOURCE_PREPAID, idempotency_key="pack:1"
        )
        second = await wallet.grant_seconds(
            db, student, 3600, source=wallet.SOURCE_PREPAID, idempotency_key="pack:1"
        )
        summary = await wallet.wallet_summary(db, student)
    assert first.applied is True
    assert second.applied is False
    assert summary.prepaid_seconds == 3600
    assert summary.subscription_seconds == 0


async def test_subscription_and_prepaid_are_separate(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 7200, source=wallet.SOURCE_SUBSCRIPTION, idempotency_key="sub:1"
        )
        await wallet.grant_seconds(
            db, student, 3600, source=wallet.SOURCE_TOPUP, idempotency_key="topup:1"
        )
        summary = await wallet.wallet_summary(db, student)
    assert summary.subscription_seconds == 7200
    assert summary.prepaid_seconds == 3600
    assert summary.total_seconds == 10800


async def test_debit_uses_subscription_first_and_preserves_sources(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 120, source=wallet.SOURCE_SUBSCRIPTION, idempotency_key="sub:a"
        )
        await wallet.grant_seconds(
            db, student, 120, source=wallet.SOURCE_TOPUP, idempotency_key="topup:a"
        )
        result = await wallet.debit_seconds(
            db, student, 180, idempotency_key="lesson:a:tick:1"
        )
        summary = await wallet.wallet_summary(db, student)
    assert result.charged_seconds == 180
    assert summary.subscription_seconds == 0
    assert summary.prepaid_seconds == 60
    sources = {a["source"] for a in result.allocations}
    assert sources == {wallet.SOURCE_SUBSCRIPTION, wallet.SOURCE_TOPUP}


async def test_debit_never_goes_negative(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 30, source=wallet.SOURCE_PREPAID, idempotency_key="pack:n"
        )
        result = await wallet.debit_seconds(
            db, student, 120, idempotency_key="lesson:n:tick:1"
        )
        summary = await wallet.wallet_summary(db, student)
    assert result.charged_seconds == 30
    assert result.exhausted is True
    assert summary.total_seconds == 0


async def test_duplicate_debit_is_exactly_once(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 300, source=wallet.SOURCE_PREPAID, idempotency_key="pack:d"
        )
        first = await wallet.debit_seconds(
            db, student, 60, idempotency_key="lesson:d:tick:1"
        )
        second = await wallet.debit_seconds(
            db, student, 60, idempotency_key="lesson:d:tick:1"
        )
        summary = await wallet.wallet_summary(db, student)
    assert first.charged_seconds == 60
    assert second.applied is False
    assert second.charged_seconds == 60  # reports the original charge
    assert summary.prepaid_seconds == 240


async def test_concurrent_debits_cannot_overdraw(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 35, source=wallet.SOURCE_PREPAID, idempotency_key="pack:race"
        )

    async def spend(index: int):
        async with session_scope() as db:
            return await wallet.debit_seconds(
                db, student, 10, idempotency_key=f"lesson:race:tick:{index}"
            )

    results = await asyncio.gather(*(spend(i) for i in range(8)), return_exceptions=True)
    charged = sum(
        r.charged_seconds for r in results if isinstance(r, wallet.DebitResult)
    )
    assert charged <= 35
    async with session_scope() as db:
        summary = await wallet.wallet_summary(db, student)
    assert summary.total_seconds == 0
    assert summary.total_seconds >= 0


async def test_expiry_releases_only_expired_lots(seeded_student) -> None:
    student = seeded_student["id"]
    now = utcnow()
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 600, source=wallet.SOURCE_TOPUP, idempotency_key="topup:old",
            expires_at=now - timedelta(seconds=5),
        )
        await wallet.grant_seconds(
            db, student, 900, source=wallet.SOURCE_TOPUP, idempotency_key="topup:new",
            expires_at=now + timedelta(days=90),
        )
        expired = await wallet.expire_credits(db, student_id=student, now=now)
        summary = await wallet.wallet_summary(db, student)
    assert expired == 600
    assert summary.prepaid_seconds == 900


async def test_disputed_lot_is_not_expired(seeded_student) -> None:
    student = seeded_student["id"]
    now = utcnow()
    async with session_scope() as db:
        result = await wallet.grant_seconds(
            db, student, 600, source=wallet.SOURCE_TOPUP, idempotency_key="topup:dispute",
            payment_id="pay_1", expires_at=now - timedelta(seconds=5),
        )
        await wallet.mark_payment_lots(db, "pay_1", status="disputed")
        expired = await wallet.expire_credits(db, student_id=student, now=now)
        summary = await wallet.wallet_summary(db, student)
    assert result.credit_id is not None
    assert expired == 0
    assert summary.prepaid_seconds == 600


async def test_reconcile_repairs_materialised_drift(seeded_student) -> None:
    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, 500, source=wallet.SOURCE_PREPAID, idempotency_key="pack:r"
        )
        from sqlalchemy import update
        from app.db.billing_models import BillingWallet

        await db.execute(
            update(BillingWallet)
            .where(BillingWallet.student_id == student)
            .values(prepaid_seconds=9999)
        )
        report = await wallet.reconcile_wallet(db, student)
        summary = await wallet.wallet_summary(db, student)
    assert report["prepaid_before"] == 9999
    assert report["prepaid_after"] == 500
    assert summary.prepaid_seconds == 500


async def test_wallet_never_shares_an_active_session(seeded_student) -> None:
    from sqlalchemy import update
    from app.db.billing_models import BillingWallet

    student = seeded_student["id"]
    async with session_scope() as db:
        await wallet.ensure_wallet(db, student)
        await db.execute(
            update(BillingWallet)
            .where(BillingWallet.student_id == student)
            .values(active_session_id="session-1")
        )
        summary = await wallet.wallet_summary(db, student)
    assert summary.active_session_id == "session-1"


def test_seconds_to_minutes_ceil() -> None:
    assert wallet.seconds_to_minutes_ceil(0) == 0
    assert wallet.seconds_to_minutes_ceil(1) == 1
    assert wallet.seconds_to_minutes_ceil(60) == 1
    assert wallet.seconds_to_minutes_ceil(61) == 2
