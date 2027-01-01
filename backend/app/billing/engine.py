"""Server-authoritative tutoring-time billing engine.

A lesson is billable only once the authenticated Grok session is established.
The engine measures elapsed time with the **backend** clock, debits seconds from
the wallet (subscription allowance first, then prepaid credits), emits the
10/5/1-minute warning levels, and stops a session at zero without ever allowing
a negative balance.

Concurrency and recovery
------------------------
* ``billing_wallets.active_session_id`` is claimed with a conditional UPDATE:
  two lesson sockets can never spend the same balance.
* Every debit is keyed by ``session:<id>:<previous tick timestamp>`` so a
  retried tick, a duplicate event or a reconnect settles exactly once.
* Ticks are capped by ``billing_tick_seconds * 3`` so a server restart or a
  process stall can never retroactively charge downtime; orphaned sessions are
  reconciled at startup.
* Pauses are explicit (client ``session.pause`` / ``session.resume``); the
  policy is "paused = not billable".
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import wallet
from app.config import Settings
from app.db.base import utcnow
from app.db.billing_models import BillingSession, BillingWallet

logger = logging.getLogger(__name__)

STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_ENDED = "ended"
STATUS_ORPHANED = "orphaned"

REASON_OK = "ok"
REASON_INSUFFICIENT = "insufficient_balance"
REASON_CONCURRENT = "concurrent_session"
REASON_FREE = "billing_disabled"
REASON_EXHAUSTED = "balance_exhausted"
REASON_SERVER_RESTART = "server_restart"
REASON_CLIENT = "client_ended"


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@dataclass
class SessionStart:
    allowed: bool
    reason: str
    session_id: str | None = None
    billable: bool = True
    remaining_seconds: int = 0
    subscription_seconds: int = 0
    prepaid_seconds: int = 0
    warnings: list[int] = field(default_factory=list)


@dataclass
class SessionTick:
    active: bool
    session_id: str
    charged_seconds: int = 0
    remaining_seconds: int = 0
    seconds_billed: int = 0
    exhausted: bool = False
    warn_seconds: int | None = None
    wind_down: bool = False
    reason: str = REASON_OK


@dataclass
class SessionSummary:
    session_id: str
    seconds_billed: int
    remaining_seconds: int
    reason: str
    ended_at: datetime | None = None


# ---------------------------------------------------------------------------
# Pre-flight / start
# ---------------------------------------------------------------------------


async def preflight(
    db: AsyncSession, student_id: str, settings: Settings
) -> SessionStart:
    """Read-only balance check performed before opening a paid Grok session."""
    await wallet.expire_credits(db, student_id=student_id)
    summary = await wallet.wallet_summary(db, student_id)
    if not settings.billing_enforced:
        return SessionStart(
            allowed=True,
            reason=REASON_FREE,
            billable=False,
            remaining_seconds=summary.total_seconds,
            subscription_seconds=summary.subscription_seconds,
            prepaid_seconds=summary.prepaid_seconds,
        )
    if summary.active_session_id is not None:
        other = await db.get(BillingSession, summary.active_session_id)
        if other is not None and other.status in {STATUS_ACTIVE, STATUS_PAUSED}:
            cutoff = utcnow() - timedelta(seconds=max(30, int(settings.billing_orphan_timeout_seconds)))
            last = _as_aware(other.last_tick_at) or _as_aware(other.started_at) or cutoff
            if last < cutoff:
                logger.warning(
                    "billing stale active session auto-reconciled student=%s session=%s last_tick=%s",
                    student_id, other.id, other.last_tick_at,
                )
                await end_session(
                    db, other.id, settings, reason=REASON_SERVER_RESTART, now=utcnow()
                )
                await db.execute(
                    update(BillingSession)
                    .where(BillingSession.id == other.id)
                    .values(status=STATUS_ORPHANED)
                )
                await db.flush()
                summary = await wallet.wallet_summary(db, student_id)
            else:
                return SessionStart(
                    allowed=False,
                    reason=REASON_CONCURRENT,
                    remaining_seconds=summary.total_seconds,
                    subscription_seconds=summary.subscription_seconds,
                    prepaid_seconds=summary.prepaid_seconds,
                )
        else:
            # Dangling wallet pointer; clear it so the student is not stuck.
            await db.execute(
                update(BillingWallet)
                .where(
                    BillingWallet.student_id == student_id,
                    BillingWallet.active_session_id == summary.active_session_id,
                )
                .values(active_session_id=None, version=BillingWallet.version + 1)
            )
            await db.flush()
            summary = await wallet.wallet_summary(db, student_id)
    if summary.total_seconds < int(settings.billing_min_start_seconds):
        return SessionStart(
            allowed=False,
            reason=REASON_INSUFFICIENT,
            remaining_seconds=summary.total_seconds,
            subscription_seconds=summary.subscription_seconds,
            prepaid_seconds=summary.prepaid_seconds,
        )
    return SessionStart(
        allowed=True,
        reason=REASON_OK,
        remaining_seconds=summary.total_seconds,
        subscription_seconds=summary.subscription_seconds,
        prepaid_seconds=summary.prepaid_seconds,
    )


async def begin_session(
    db: AsyncSession,
    *,
    student_id: str,
    lesson_id: str | None,
    lease_id: str,
    settings: Settings,
    model: str | None = None,
    billable: bool | None = None,
) -> SessionStart:
    """Open one billing session. Idempotent by [lease_id]."""
    existing = (
        await db.execute(
            select(BillingSession).where(
                BillingSession.lease_id == lease_id,
                BillingSession.status.in_((STATUS_ACTIVE, STATUS_PAUSED)),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        summary = await wallet.wallet_summary(db, student_id)
        return SessionStart(
            allowed=True,
            reason=REASON_OK,
            session_id=existing.id,
            billable=(existing.detail or {}).get("billable", True),
            remaining_seconds=summary.total_seconds,
            subscription_seconds=summary.subscription_seconds,
            prepaid_seconds=summary.prepaid_seconds,
        )

    await wallet.ensure_wallet(db, student_id)
    enforced = settings.billing_enforced if billable is None else billable
    check = await preflight(db, student_id, settings)
    if enforced and not check.allowed:
        return check

    now = utcnow()
    session = BillingSession(
        lesson_id=lesson_id,
        student_id=student_id,
        lease_id=lease_id,
        status=STATUS_ACTIVE,
        started_at=now,
        last_tick_at=now,
        seconds_billed=0,
        grok_model=model,
        detail={"billable": bool(enforced)},
    )
    try:
        async with db.begin_nested():
            db.add(session)
            await db.flush()
            if enforced:
                claimed = await db.execute(
                    update(BillingWallet)
                    .where(
                        BillingWallet.student_id == student_id,
                        BillingWallet.active_session_id.is_(None),
                    )
                    .values(active_session_id=session.id, version=BillingWallet.version + 1)
                )
                if claimed.rowcount != 1:
                    raise _Concurrent()
    except _Concurrent:
        return SessionStart(
            allowed=False,
            reason=REASON_CONCURRENT,
            remaining_seconds=check.remaining_seconds,
            subscription_seconds=check.subscription_seconds,
            prepaid_seconds=check.prepaid_seconds,
        )
    logger.info(
        "billing session started session=%s student=%s lesson=%s billable=%s",
        session.id, student_id, lesson_id, enforced,
    )
    return SessionStart(
        allowed=True,
        reason=REASON_OK if enforced else REASON_FREE,
        session_id=session.id,
        billable=bool(enforced),
        remaining_seconds=check.remaining_seconds,
        subscription_seconds=check.subscription_seconds,
        prepaid_seconds=check.prepaid_seconds,
    )


class _Concurrent(Exception):
    pass


# ---------------------------------------------------------------------------
# Ticking
# ---------------------------------------------------------------------------


def _warning_for(remaining: int, last: int | None, thresholds: Iterable[int]) -> int | None:
    for threshold in sorted(int(t) for t in thresholds):
        if remaining <= threshold and (last is None or last > threshold):
            return threshold
    return None


async def tick_session(
    db: AsyncSession,
    session_id: str,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> SessionTick:
    """Settle the seconds elapsed since the previous tick, at most once."""
    now = _as_aware(now) or utcnow()
    session = await db.get(BillingSession, session_id)
    if session is None:
        return SessionTick(active=False, session_id=session_id, reason="unknown_session")
    if session.status in {STATUS_ENDED, STATUS_ORPHANED}:
        summary = await wallet.wallet_summary(db, session.student_id)
        return SessionTick(
            active=False,
            session_id=session.id,
            remaining_seconds=summary.total_seconds,
            seconds_billed=int(session.seconds_billed or 0),
            exhausted=summary.total_seconds <= 0,
            reason=session.end_reason or STATUS_ENDED,
        )

    last = _as_aware(session.last_tick_at) or now
    if session.status == STATUS_PAUSED:
        # Time while paused is not billable; move the clock forward.
        if now > last:
            await db.execute(
                update(BillingSession)
                .where(BillingSession.id == session.id, BillingSession.last_tick_at == last)
                .values(last_tick_at=now)
            )
            await db.flush()
        summary = await wallet.wallet_summary(db, session.student_id)
        return SessionTick(
            active=True,
            session_id=session.id,
            remaining_seconds=summary.total_seconds,
            seconds_billed=int(session.seconds_billed or 0),
            exhausted=summary.total_seconds <= 0,
            reason=STATUS_PAUSED,
        )

    elapsed = int((now - last).total_seconds())
    if elapsed <= 0:
        summary = await wallet.wallet_summary(db, session.student_id)
        return SessionTick(
            active=True,
            session_id=session.id,
            remaining_seconds=summary.total_seconds,
            seconds_billed=int(session.seconds_billed or 0),
            exhausted=summary.total_seconds <= 0,
        )
    # Never charge more than a few ticks: a restart, a long GC pause or a
    # process stall must not bill the downtime.
    cap = max(1, int(settings.billing_tick_seconds)) * 3
    elapsed = min(elapsed, cap)
    idempotency_key = f"session:{session.id}:{last.isoformat()}"

    is_billable = bool((session.detail or {}).get("billable", True))
    charged = 0
    remaining = 0
    if is_billable:
        debit = await wallet.debit_seconds(
            db,
            session.student_id,
            elapsed,
            idempotency_key=idempotency_key,
            lesson_id=session.lesson_id,
            session_id=session.id,
            detail={"tick": last.isoformat()},
        )
        charged = debit.charged_seconds if debit.applied else 0
        remaining = debit.remaining_seconds
    else:
        summary = await wallet.wallet_summary(db, session.student_id)
        remaining = summary.total_seconds

    updated = await db.execute(
        update(BillingSession)
        .where(
            BillingSession.id == session.id,
            BillingSession.last_tick_at == last,
            BillingSession.status == STATUS_ACTIVE,
        )
        .values(
            last_tick_at=now,
            seconds_billed=BillingSession.seconds_billed + charged,
        )
    )
    if updated.rowcount != 1:
        # Another worker settled this tick; the ledger key made the debit
        # idempotent, so simply report the current state.
        await db.refresh(session)
        summary = await wallet.wallet_summary(db, session.student_id)
        return SessionTick(
            active=True,
            session_id=session.id,
            remaining_seconds=summary.total_seconds,
            seconds_billed=int(session.seconds_billed or 0),
            exhausted=summary.total_seconds <= 0,
        )
    billed_after = int(session.seconds_billed or 0) + charged
    # Keep the identity-mapped object in sync with the SQL update so the next
    # tick computes from the new timestamp instead of replaying the old key.
    session.last_tick_at = now
    session.seconds_billed = billed_after

    warn = _warning_for(
        remaining,
        session.last_warning_seconds,
        settings.billing_warning_thresholds_seconds,
    )
    if warn is not None:
        session.last_warning_seconds = warn
    await db.flush()
    exhausted = remaining <= 0
    return SessionTick(
        active=True,
        session_id=session.id,
        charged_seconds=charged,
        remaining_seconds=remaining,
        seconds_billed=billed_after,
        exhausted=exhausted,
        warn_seconds=warn,
        wind_down=remaining <= int(settings.billing_zero_balance_grace_seconds),
    )


async def pause_session(db: AsyncSession, session_id: str) -> bool:
    result = await db.execute(
        update(BillingSession)
        .where(BillingSession.id == session_id, BillingSession.status == STATUS_ACTIVE)
        .values(status=STATUS_PAUSED, last_tick_at=utcnow())
    )
    await db.flush()
    return result.rowcount == 1


async def resume_session(db: AsyncSession, session_id: str) -> bool:
    result = await db.execute(
        update(BillingSession)
        .where(BillingSession.id == session_id, BillingSession.status == STATUS_PAUSED)
        .values(status=STATUS_ACTIVE, last_tick_at=utcnow())
    )
    await db.flush()
    return result.rowcount == 1


# ---------------------------------------------------------------------------
# End / reconcile
# ---------------------------------------------------------------------------


async def end_session(
    db: AsyncSession,
    session_id: str,
    settings: Settings,
    *,
    reason: str = REASON_CLIENT,
    now: datetime | None = None,
) -> SessionSummary:
    """Settle the final seconds, release the wallet and close the session."""
    session = await db.get(BillingSession, session_id)
    if session is None:
        return SessionSummary(session_id, 0, 0, "unknown_session")
    if session.status in {STATUS_ENDED, STATUS_ORPHANED}:
        summary = await wallet.wallet_summary(db, session.student_id)
        return SessionSummary(
            session.id,
            int(session.seconds_billed or 0),
            summary.total_seconds,
            session.end_reason or STATUS_ENDED,
            _as_aware(session.ended_at),
        )
    await tick_session(db, session_id, settings, now=now)
    await db.refresh(session)
    billed = int(session.seconds_billed or 0)
    ended_at = _as_aware(now) or utcnow()
    await db.execute(
        update(BillingSession)
        .where(BillingSession.id == session.id)
        .values(status=STATUS_ENDED, ended_at=ended_at, end_reason=reason)
    )
    if bool((session.detail or {}).get("billable", True)):
        await db.execute(
            update(BillingWallet)
            .where(
                BillingWallet.student_id == session.student_id,
                BillingWallet.active_session_id == session.id,
            )
            .values(active_session_id=None, version=BillingWallet.version + 1)
        )
    await db.flush()
    summary = await wallet.wallet_summary(db, session.student_id)
    logger.info(
        "billing session ended session=%s seconds=%s reason=%s remaining=%s",
        session.id, billed, reason, summary.total_seconds,
    )
    return SessionSummary(
        session.id,
        billed,
        summary.total_seconds,
        reason,
        ended_at,
    )


async def reconcile_orphans(
    db: AsyncSession,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> int:
    """Close sessions whose process disappeared (restart / crash)."""
    now = _as_aware(now) or utcnow()
    cutoff = now - timedelta(seconds=max(30, int(settings.billing_orphan_timeout_seconds)))
    stale = (
        await db.execute(
            select(BillingSession).where(
                BillingSession.status.in_((STATUS_ACTIVE, STATUS_PAUSED)),
                BillingSession.last_tick_at < cutoff,
            )
        )
    ).scalars().all()
    for session in stale:
        # tick_session caps the charge to a few ticks, so downtime is free.
        await end_session(
            db, session.id, settings, reason=REASON_SERVER_RESTART, now=now
        )
        await db.execute(
            update(BillingSession)
            .where(BillingSession.id == session.id)
            .values(status=STATUS_ORPHANED)
        )
    # Release wallet pointers whose session is gone.
    active_ids = (
        await db.execute(
            select(BillingWallet.active_session_id).where(
                BillingWallet.active_session_id.is_not(None)
            )
        )
    ).scalars().all()
    for active_id in active_ids:
        row = await db.get(BillingSession, active_id)
        if row is None or row.status not in {STATUS_ACTIVE, STATUS_PAUSED}:
            await db.execute(
                update(BillingWallet)
                .where(BillingWallet.active_session_id == active_id)
                .values(active_session_id=None, version=BillingWallet.version + 1)
            )
    if stale:
        await db.flush()
        logger.info("billing reconciled orphaned sessions=%s", len(stale))
    return len(stale)


async def session_snapshot(db: AsyncSession, session_id: str) -> dict[str, Any]:
    session = await db.get(BillingSession, session_id)
    if session is None:
        return {}
    summary = await wallet.wallet_summary(db, session.student_id)
    return {
        "session_id": session.id,
        "status": session.status,
        "seconds_billed": int(session.seconds_billed or 0),
        "remaining_seconds": summary.total_seconds,
        "subscription_seconds": summary.subscription_seconds,
        "prepaid_seconds": summary.prepaid_seconds,
        "started_at": _as_aware(session.started_at).isoformat() if session.started_at else None,
        "last_tick_at": _as_aware(session.last_tick_at).isoformat() if session.last_tick_at else None,
        "cost_estimate_minor": int(session.cost_estimate_minor or 0),
        "cost_actual_minor": int(session.cost_actual_minor or 0),
        "cost_currency": session.cost_currency,
    }


__all__ = [
    "REASON_CLIENT",
    "REASON_CONCURRENT",
    "REASON_EXHAUSTED",
    "REASON_FREE",
    "REASON_INSUFFICIENT",
    "REASON_OK",
    "REASON_SERVER_RESTART",
    "STATUS_ACTIVE",
    "STATUS_ENDED",
    "STATUS_ORPHANED",
    "STATUS_PAUSED",
    "SessionStart",
    "SessionSummary",
    "SessionTick",
    "begin_session",
    "end_session",
    "pause_session",
    "preflight",
    "reconcile_orphans",
    "resume_session",
    "session_snapshot",
    "tick_session",
]
