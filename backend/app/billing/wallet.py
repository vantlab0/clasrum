"""Atomic tutoring-time wallet + append-only ledger.

All balances are seconds. Every mutation is idempotent (unique ledger key) and
concurrency-safe (row lock on PostgreSQL, conditional UPDATE on every dialect).
A student's wallet can be held by at most one billable session at a time.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import short_id, utcnow
from app.db.billing_models import (
    BillingAuditLog,
    BillingCredit,
    BillingLedgerEntry,
    BillingWallet,
)

logger = logging.getLogger(__name__)

SOURCE_SUBSCRIPTION = "subscription"
SOURCE_PREPAID = "prepaid"
SOURCE_TOPUP = "topup"
SOURCE_PROMO = "promo"
SOURCE_MIGRATION = "migration"
SOURCE_ADJUSTMENT = "adjustment"

SOURCE_PRIORITY = {
    SOURCE_SUBSCRIPTION: 0,
    SOURCE_PREPAID: 1,
    SOURCE_TOPUP: 2,
    SOURCE_PROMO: 3,
    SOURCE_MIGRATION: 4,
    SOURCE_ADJUSTMENT: 5,
}

MAX_DEBIT_RETRIES = 5


class _RetryDebit(Exception):
    """Internal: a conditional wallet update lost a race; retry."""


@dataclass
class WalletSummary:
    student_id: str
    subscription_seconds: int
    prepaid_seconds: int
    total_seconds: int
    next_expiration: datetime | None
    legacy_usd_cents: int = 0
    legacy_ngn_kobo: int = 0
    active_session_id: str | None = None

    @property
    def minutes(self) -> int:
        return self.total_seconds // 60


@dataclass
class GrantResult:
    applied: bool
    credit_id: str | None = None
    seconds: int = 0
    transaction_id: str | None = None
    total_seconds: int = 0


@dataclass
class DebitResult:
    applied: bool
    requested_seconds: int = 0
    charged_seconds: int = 0
    remaining_seconds: int = 0
    exhausted: bool = False
    transaction_id: str | None = None
    allocations: list[dict[str, Any]] = field(default_factory=list)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def ensure_wallet(db: AsyncSession, student_id: str) -> BillingWallet:
    wallet = (
        await db.execute(
            select(BillingWallet).where(BillingWallet.student_id == student_id)
        )
    ).scalar_one_or_none()
    if wallet is not None:
        return wallet
    wallet = BillingWallet(
        student_id=student_id,
        subscription_seconds=0,
        prepaid_seconds=0,
        legacy_usd_cents=0,
        legacy_ngn_kobo=0,
        version=0,
    )
    db.add(wallet)
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError:
        wallet = (
            await db.execute(
                select(BillingWallet).where(BillingWallet.student_id == student_id)
            )
        ).scalar_one()
    return wallet


async def _locked_wallet(db: AsyncSession, student_id: str) -> BillingWallet:
    await ensure_wallet(db, student_id)
    stmt = select(BillingWallet).where(BillingWallet.student_id == student_id)
    try:
        stmt = stmt.with_for_update()
    except Exception:  # pragma: no cover - dialect without row locks
        pass
    return (await db.execute(stmt)).scalar_one()


async def _existing_ledger(db: AsyncSession, key: str) -> BillingLedgerEntry | None:
    return (
        await db.execute(
            select(BillingLedgerEntry).where(BillingLedgerEntry.idempotency_key == key)
        )
    ).scalar_one_or_none()


def _ledger(
    *,
    student_id: str,
    entry_type: str,
    amount_seconds: int,
    source_wallet: str,
    idempotency_key: str,
    lesson_id: str | None = None,
    session_id: str | None = None,
    credit_id: str | None = None,
    payment_id: str | None = None,
    period_start: datetime | None = None,
    detail: dict[str, Any] | None = None,
) -> BillingLedgerEntry:
    return BillingLedgerEntry(
        transaction_id=short_id("txn"),
        student_id=student_id,
        lesson_id=lesson_id,
        billing_session_id=session_id,
        credit_id=credit_id,
        type=entry_type,
        amount_seconds=int(amount_seconds),
        source_wallet=source_wallet,
        idempotency_key=idempotency_key,
        payment_id=payment_id,
        billing_period_start=_as_aware(period_start),
        detail=detail or {},
    )


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------


async def grant_seconds(
    db: AsyncSession,
    student_id: str,
    seconds: int,
    *,
    source: str,
    idempotency_key: str,
    expires_at: datetime | None = None,
    payment_id: str | None = None,
    subscription_id: str | None = None,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    detail: dict[str, Any] | None = None,
) -> GrantResult:
    """Credit a time lot exactly once for [idempotency_key]."""
    seconds = int(seconds)
    if seconds <= 0:
        return GrantResult(applied=False, seconds=0)
    existing = await _existing_ledger(db, idempotency_key)
    if existing is not None:
        wallet = await ensure_wallet(db, student_id)
        return GrantResult(
            applied=False,
            seconds=int(existing.amount_seconds),
            transaction_id=existing.transaction_id,
            total_seconds=wallet.total_seconds,
        )

    wallet = await _locked_wallet(db, student_id)
    credit = BillingCredit(
        student_id=student_id,
        source=source,
        seconds_granted=seconds,
        seconds_remaining=seconds,
        expires_at=_as_aware(expires_at),
        status="active",
        payment_id=payment_id,
        billing_subscription_id=subscription_id,
        billing_period_start=_as_aware(period_start),
        billing_period_end=_as_aware(period_end),
        idempotency_key=idempotency_key,
        detail=detail or {},
    )
    if source == SOURCE_SUBSCRIPTION:
        column = BillingWallet.subscription_seconds
    else:
        column = BillingWallet.prepaid_seconds
    entry = _ledger(
        student_id=student_id,
        entry_type="grant",
        amount_seconds=seconds,
        source_wallet=source,
        idempotency_key=idempotency_key,
        credit_id=credit.id,
        payment_id=payment_id,
        period_start=period_start,
        detail={
            "expires_at": expires_at.isoformat() if expires_at else None,
            "subscription_id": subscription_id,
            **(detail or {}),
        },
    )
    try:
        # The lot, the wallet mirror and the ledger entry commit or roll back
        # together (savepoint), so a duplicate delivery can never leave a
        # half-granted balance behind.
        async with db.begin_nested():
            db.add(credit)
            await db.flush()
            result = await db.execute(
                update(BillingWallet)
                .where(BillingWallet.id == wallet.id)
                .values(
                    **{column.key: column + seconds},
                    version=BillingWallet.version + 1,
                    updated_at=utcnow(),
                )
            )
            if result.rowcount != 1:  # pragma: no cover - wallet row cannot vanish
                raise RuntimeError("wallet update failed during grant")
            entry.credit_id = credit.id
            db.add(entry)
            await db.flush()
    except IntegrityError:
        # A concurrent delivery won the idempotency race.
        existing = await _existing_ledger(db, idempotency_key)
        wallet = await ensure_wallet(db, student_id)
        await db.refresh(wallet)
        return GrantResult(
            applied=False,
            seconds=int(existing.amount_seconds) if existing else 0,
            transaction_id=existing.transaction_id if existing else None,
            total_seconds=wallet.total_seconds,
        )
    await db.refresh(wallet)
    logger.info(
        "billing grant student=%s seconds=%s source=%s credit=%s",
        student_id, seconds, source, credit.id,
    )
    return GrantResult(
        applied=True,
        credit_id=credit.id,
        seconds=seconds,
        transaction_id=entry.transaction_id,
        total_seconds=wallet.total_seconds,
    )


# ---------------------------------------------------------------------------
# Debits
# ---------------------------------------------------------------------------


async def _active_lots(
    db: AsyncSession, student_id: str, now: datetime
) -> list[BillingCredit]:
    rows = (
        await db.execute(
            select(BillingCredit).where(
                BillingCredit.student_id == student_id,
                BillingCredit.status == "active",
                BillingCredit.seconds_remaining > 0,
            )
        )
    ).scalars().all()
    usable = []
    for lot in rows:
        expires = _as_aware(lot.expires_at)
        if expires is not None and expires <= now:
            continue
        usable.append(lot)
    usable.sort(
        key=lambda lot: (
            SOURCE_PRIORITY.get(lot.source, 9),
            _as_aware(lot.expires_at) or datetime.max.replace(tzinfo=timezone.utc),
            lot.granted_at,
        )
    )
    return usable


async def debit_seconds(
    db: AsyncSession,
    student_id: str,
    seconds: int,
    *,
    idempotency_key: str,
    lesson_id: str | None = None,
    session_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> DebitResult:
    """Consume up to [seconds]; never goes negative; exactly-once by key."""
    seconds = max(0, int(seconds))
    if seconds == 0:
        wallet = await ensure_wallet(db, student_id)
        return DebitResult(
            applied=False, remaining_seconds=wallet.total_seconds,
            exhausted=wallet.total_seconds <= 0,
        )
    existing = await _existing_ledger(db, idempotency_key)
    if existing is not None:
        wallet = await ensure_wallet(db, student_id)
        return DebitResult(
            applied=False,
            requested_seconds=seconds,
            charged_seconds=-int(existing.amount_seconds),
            remaining_seconds=wallet.total_seconds,
            exhausted=wallet.total_seconds <= 0,
            transaction_id=existing.transaction_id,
            allocations=list((existing.detail or {}).get("allocations") or []),
        )

    for attempt in range(MAX_DEBIT_RETRIES):
        wallet = await _locked_wallet(db, student_id)
        available = wallet.total_seconds
        charge = min(seconds, available)
        if charge <= 0:
            return DebitResult(
                applied=True, requested_seconds=seconds, charged_seconds=0,
                remaining_seconds=0, exhausted=True,
            )
        sub_take = min(charge, max(0, int(wallet.subscription_seconds)))
        prepaid_take = charge - sub_take
        allocations: list[dict[str, Any]] = []
        remaining_to_allocate = charge
        entry: BillingLedgerEntry | None = None
        try:
            # One savepoint per attempt: a conditional-update race or a
            # duplicate ledger key rolls the attempt back completely without
            # touching the caller's other pending work (transcripts, lesson
            # counters, …).
            async with db.begin_nested():
                result = await db.execute(
                    update(BillingWallet)
                    .where(
                        BillingWallet.id == wallet.id,
                        BillingWallet.subscription_seconds >= sub_take,
                        BillingWallet.prepaid_seconds >= prepaid_take,
                    )
                    .values(
                        subscription_seconds=BillingWallet.subscription_seconds - sub_take,
                        prepaid_seconds=BillingWallet.prepaid_seconds - prepaid_take,
                        version=BillingWallet.version + 1,
                        updated_at=utcnow(),
                    )
                )
                if result.rowcount != 1:
                    raise _RetryDebit()
                now = utcnow()
                for lot in await _active_lots(db, student_id, now):
                    if remaining_to_allocate <= 0:
                        break
                    portion = min(remaining_to_allocate, int(lot.seconds_remaining))
                    if portion <= 0:
                        continue
                    lot_result = await db.execute(
                        update(BillingCredit)
                        .where(
                            BillingCredit.id == lot.id,
                            BillingCredit.seconds_remaining >= portion,
                        )
                        .values(
                            seconds_remaining=BillingCredit.seconds_remaining - portion,
                            updated_at=utcnow(),
                        )
                    )
                    if lot_result.rowcount != 1:
                        continue
                    remaining_to_allocate -= portion
                    allocations.append(
                        {
                            "credit_id": lot.id,
                            "source": lot.source,
                            "seconds": portion,
                            "expires_at": lot.expires_at.isoformat() if lot.expires_at else None,
                        }
                    )
                    await db.execute(
                        update(BillingCredit)
                        .where(
                            BillingCredit.id == lot.id,
                            BillingCredit.seconds_remaining == 0,
                        )
                        .values(status="exhausted")
                    )

                entry = _ledger(
                    student_id=student_id,
                    entry_type="debit",
                    amount_seconds=-charge,
                    source_wallet=(
                        SOURCE_SUBSCRIPTION
                        if prepaid_take == 0
                        else SOURCE_PREPAID
                        if sub_take == 0
                        else "mixed"
                    ),
                    idempotency_key=idempotency_key,
                    lesson_id=lesson_id,
                    session_id=session_id,
                    detail={
                        "allocations": allocations,
                        "requested_seconds": seconds,
                        "subscription_seconds": sub_take,
                        "prepaid_seconds": prepaid_take,
                        "unallocated_seconds": remaining_to_allocate,
                        **(detail or {}),
                    },
                )
                db.add(entry)
                await db.flush()
        except _RetryDebit:
            continue
        except IntegrityError:
            existing = await _existing_ledger(db, idempotency_key)
            wallet = await ensure_wallet(db, student_id)
            await db.refresh(wallet)
            return DebitResult(
                applied=False,
                requested_seconds=seconds,
                charged_seconds=-int(existing.amount_seconds) if existing else 0,
                remaining_seconds=wallet.total_seconds,
                exhausted=wallet.total_seconds <= 0,
                transaction_id=existing.transaction_id if existing else None,
                allocations=list((existing.detail or {}).get("allocations") or []) if existing else [],
            )
        await db.refresh(wallet)
        if remaining_to_allocate > 0:
            logger.warning(
                "billing lot allocation short by %s seconds student=%s",
                remaining_to_allocate, student_id,
            )
        return DebitResult(
            applied=True,
            requested_seconds=seconds,
            charged_seconds=charge,
            remaining_seconds=wallet.total_seconds,
            exhausted=wallet.total_seconds <= 0,
            transaction_id=entry.transaction_id if entry else None,
            allocations=allocations,
        )
    raise RuntimeError("could not debit the tutoring wallet after retries")


# ---------------------------------------------------------------------------
# Expiration / disputes / reconciliation
# ---------------------------------------------------------------------------


async def expire_credits(
    db: AsyncSession,
    *,
    student_id: str | None = None,
    now: datetime | None = None,
) -> int:
    """Expire time lots past their date, unless payment is unresolved.

    Disputed / refunded lots are held (``status='disputed'``) and never
    silently disappear while reconciliation is pending.
    """
    now = now or utcnow()
    stmt = select(BillingCredit).where(
        BillingCredit.status == "active",
        BillingCredit.seconds_remaining > 0,
    )
    if student_id:
        stmt = stmt.where(BillingCredit.student_id == student_id)
    lots = (await db.execute(stmt)).scalars().all()
    expired = 0
    for lot in lots:
        expires = _as_aware(lot.expires_at)
        period_end = _as_aware(lot.billing_period_end)
        deadline = expires
        if lot.source == SOURCE_SUBSCRIPTION and period_end is not None:
            # Subscription allowances do not roll over.
            deadline = period_end if deadline is None else min(deadline, period_end)
        if deadline is None or deadline > now:
            continue
        if (lot.detail or {}).get("expiration_hold"):
            continue
        remaining = int(lot.seconds_remaining)
        wallet = await _locked_wallet(db, lot.student_id)
        column = (
            BillingWallet.subscription_seconds
            if lot.source == SOURCE_SUBSCRIPTION
            else BillingWallet.prepaid_seconds
        )
        await db.execute(
            update(BillingWallet)
            .where(BillingWallet.id == wallet.id)
            .values(**{column.key: column - remaining}, version=BillingWallet.version + 1)
        )
        await db.execute(
            update(BillingCredit)
            .where(BillingCredit.id == lot.id)
            .values(status="expired", seconds_remaining=0, updated_at=utcnow())
        )
        db.add(
            _ledger(
                student_id=lot.student_id,
                entry_type="expire",
                amount_seconds=-remaining,
                source_wallet=lot.source,
                idempotency_key=f"expire:{lot.id}",
                credit_id=lot.id,
                detail={"deadline": deadline.isoformat()},
            )
        )
        expired += remaining
    if expired:
        await db.flush()
        logger.info("billing expired seconds=%s", expired)
    return expired


async def mark_payment_lots(
    db: AsyncSession,
    payment_id: str,
    *,
    status: str,
    hold_expiration: bool = True,
) -> int:
    """Reflect a refund/chargeback on every lot from [payment_id]."""
    lots = (
        await db.execute(select(BillingCredit).where(BillingCredit.payment_id == payment_id))
    ).scalars().all()
    changed = 0
    for lot in lots:
        detail = dict(lot.detail or {})
        detail["expiration_hold"] = hold_expiration
        detail["payment_status"] = status
        lot.detail = detail
        if status in {"refunded", "disputed"}:
            lot.status = "disputed"
        changed += 1
    await db.flush()
    return changed


async def wallet_summary(db: AsyncSession, student_id: str) -> WalletSummary:
    wallet = await ensure_wallet(db, student_id)
    next_expiration = (
        await db.execute(
            select(BillingCredit.expires_at)
            .where(
                BillingCredit.student_id == student_id,
                BillingCredit.status == "active",
                BillingCredit.seconds_remaining > 0,
                BillingCredit.expires_at.is_not(None),
            )
            .order_by(BillingCredit.expires_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    return WalletSummary(
        student_id=student_id,
        subscription_seconds=max(0, int(wallet.subscription_seconds)),
        prepaid_seconds=max(0, int(wallet.prepaid_seconds)),
        total_seconds=wallet.total_seconds,
        next_expiration=_as_aware(next_expiration),
        legacy_usd_cents=int(wallet.legacy_usd_cents or 0),
        legacy_ngn_kobo=int(wallet.legacy_ngn_kobo or 0),
        active_session_id=wallet.active_session_id,
    )


async def reconcile_wallet(db: AsyncSession, student_id: str) -> dict[str, int]:
    """Recompute materialised totals from active lots (admin/repair path)."""
    now = utcnow()
    lots = (
        await db.execute(
            select(BillingCredit).where(
                BillingCredit.student_id == student_id,
                BillingCredit.status == "active",
            )
        )
    ).scalars().all()
    sub = prepaid = 0
    for lot in lots:
        remaining = max(0, int(lot.seconds_remaining))
        expires = _as_aware(lot.expires_at)
        if expires is not None and expires <= now:
            continue
        if lot.source == SOURCE_SUBSCRIPTION:
            sub += remaining
        else:
            prepaid += remaining
    wallet = await _locked_wallet(db, student_id)
    before = {"subscription": int(wallet.subscription_seconds), "prepaid": int(wallet.prepaid_seconds)}
    await db.execute(
        update(BillingWallet)
        .where(BillingWallet.id == wallet.id)
        .values(subscription_seconds=sub, prepaid_seconds=prepaid, version=BillingWallet.version + 1)
    )
    await db.flush()
    return {
        "subscription_before": before["subscription"],
        "prepaid_before": before["prepaid"],
        "subscription_after": sub,
        "prepaid_after": prepaid,
    }


async def audit(
    db: AsyncSession,
    *,
    action: str,
    entity: str,
    entity_id: str | None = None,
    actor_id: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> BillingAuditLog:
    row = BillingAuditLog(
        actor_id=actor_id,
        action=action,
        entity=entity,
        entity_id=entity_id,
        before=before or {},
        after=after or {},
        ip_address=ip_address,
    )
    db.add(row)
    await db.flush()
    return row


def seconds_to_minutes_ceil(seconds: int) -> int:
    return (max(0, int(seconds)) + 59) // 60


__all__ = [
    "GrantResult",
    "DebitResult",
    "SOURCE_ADJUSTMENT",
    "SOURCE_MIGRATION",
    "SOURCE_PREPAID",
    "SOURCE_PROMO",
    "SOURCE_SUBSCRIPTION",
    "SOURCE_TOPUP",
    "WalletSummary",
    "audit",
    "debit_seconds",
    "ensure_wallet",
    "expire_credits",
    "grant_seconds",
    "mark_payment_lots",
    "reconcile_wallet",
    "seconds_to_minutes_ceil",
    "wallet_summary",
]
