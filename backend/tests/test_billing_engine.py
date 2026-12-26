"""Seconds-based billing engine: concurrency, warnings, pause, restart."""
from __future__ import annotations

from datetime import timedelta

from app.billing import engine, wallet
from app.config import Settings
from app.db.base import utcnow
from app.db.session import session_scope


def _settings(**overrides) -> Settings:
    values = dict(
        billing_enforcement_enabled=True,
        billing_tick_seconds=5,
        billing_warning_thresholds_seconds=[600, 300, 60],
        billing_min_start_seconds=30,
        billing_zero_balance_grace_seconds=10,
        billing_orphan_timeout_seconds=120,
        paystack_secret_key="",
        paddle_api_key="",
        paddle_webhook_secret="",
        google_play_package_name="",
        google_play_service_account_json="",
        subscriptions_enabled=False,
        bachs_api_key="",
        bachs_webhook_secret="",
    )
    values.update(overrides)
    return Settings(**values)


async def _grant(student: str, seconds: int, key: str = "pack:test") -> None:
    async with session_scope() as db:
        await wallet.grant_seconds(
            db, student, seconds, source=wallet.SOURCE_PREPAID, idempotency_key=key
        )


async def test_start_denied_without_balance(seeded_student, make_lesson) -> None:
    lesson = await make_lesson(seeded_student)
    async with session_scope() as db:
        result = await engine.begin_session(
            db,
            student_id=seeded_student["id"],
            lesson_id=lesson["id"],
            lease_id="lease-1",
            settings=_settings(),
        )
    assert result.allowed is False
    assert result.reason == engine.REASON_INSUFFICIENT


async def test_start_is_free_when_billing_disabled(seeded_student, make_lesson) -> None:
    lesson = await make_lesson(seeded_student)
    async with session_scope() as db:
        result = await engine.begin_session(
            db,
            student_id=seeded_student["id"],
            lesson_id=lesson["id"],
            lease_id="lease-free",
            settings=_settings(billing_enforcement_enabled=False),
        )
    assert result.allowed is True
    assert result.reason == engine.REASON_FREE
    assert result.billable is False


async def test_only_one_active_session_per_student(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    async with session_scope() as db:
        first = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-a", settings=_settings(),
        )
        second = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-b", settings=_settings(),
        )
    assert first.allowed is True
    assert second.allowed is False
    assert second.reason == engine.REASON_CONCURRENT


async def test_same_lease_is_idempotent_on_reconnect(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    async with session_scope() as db:
        first = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-same", settings=_settings(),
        )
        again = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-same", settings=_settings(),
        )
    assert first.session_id == again.session_id


async def test_tick_charges_elapsed_seconds_and_caps(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-tick", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        base = session.last_tick_at
        tick = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=10)
        )
        # A 2-minute "stall" only charges the capped window.
        tick2 = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=130)
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert tick.charged_seconds == 10
    assert tick2.charged_seconds == 15
    assert summary.prepaid_seconds == 575


async def test_duplicate_tick_is_exactly_once(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-dup", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        base = session.last_tick_at
        await engine.tick_session(db, start.session_id, settings, now=base + timedelta(seconds=12))
        # Simulate a crash before the session row was updated: replay the same tick.
        session.last_tick_at = base
        await db.flush()
        replay = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=12)
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert replay.charged_seconds == 0
    assert summary.prepaid_seconds == 588


async def test_warning_thresholds_fire_once(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 68)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-warn", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        base = session.last_tick_at
        first = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=10)
        )
        second = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=20)
        )
    assert first.warn_seconds == 60
    assert second.warn_seconds is None


async def test_pause_policy_excludes_paused_time(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-pause", settings=settings,
        )
        await engine.pause_session(db, start.session_id)
        session = await db.get(engine.BillingSession, start.session_id)
        base = session.last_tick_at
        paused = await engine.tick_session(
            db, start.session_id, settings, now=base + timedelta(seconds=60)
        )
        await engine.resume_session(db, start.session_id)
        session = await db.get(engine.BillingSession, start.session_id)
        resumed_at = session.last_tick_at
        resumed = await engine.tick_session(
            db, start.session_id, settings, now=resumed_at + timedelta(seconds=7)
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert paused.charged_seconds == 0
    assert resumed.charged_seconds == 7
    assert summary.prepaid_seconds == 593


async def test_end_settles_and_releases_wallet(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-end", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        summary = await engine.end_session(
            db, start.session_id, settings,
            now=session.last_tick_at + timedelta(seconds=9),
        )
        wallet_summary = await wallet.wallet_summary(db, seeded_student["id"])
        next_start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-next", settings=settings,
        )
    assert summary.seconds_billed == 9
    assert wallet_summary.prepaid_seconds == 591
    assert wallet_summary.active_session_id is None
    assert next_start.allowed is True


async def test_orphan_reconciliation_does_not_bill_downtime(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 600)
    lesson = await make_lesson(seeded_student)
    settings = _settings()
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-orphan", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        session.last_tick_at = utcnow() - timedelta(minutes=30)
        await db.flush()
        reconciled = await engine.reconcile_orphans(db, settings)
        summary = await wallet.wallet_summary(db, seeded_student["id"])
        await db.refresh(session)
    assert reconciled == 1
    # Only the capped window is charged, never the 30-minute outage.
    assert summary.prepaid_seconds == 600 - 15
    assert session.status == engine.STATUS_ORPHANED
    assert summary.active_session_id is None


async def test_zero_balance_is_never_negative(seeded_student, make_lesson) -> None:
    await _grant(seeded_student["id"], 12)
    lesson = await make_lesson(seeded_student)
    settings = _settings(billing_min_start_seconds=1)
    async with session_scope() as db:
        start = await engine.begin_session(
            db, student_id=seeded_student["id"], lesson_id=lesson["id"],
            lease_id="lease-zero", settings=settings,
        )
        session = await db.get(engine.BillingSession, start.session_id)
        tick = await engine.tick_session(
            db, start.session_id, settings,
            now=session.last_tick_at + timedelta(seconds=12),
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert tick.charged_seconds == 12
    assert tick.exhausted is True
    assert tick.wind_down is True
    assert summary.total_seconds == 0
