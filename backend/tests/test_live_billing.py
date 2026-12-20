"""Subscription live-tutorial gating: entitlement + daily-minutes decisions.

These are the provider-agnostic billing tests. The voice-session ticker tests at
the end drive the Grok lesson bridge's billing loop with a fake socket; lesson
ending is stubbed at the lessons-service boundary so graph persistence is not
involved.
"""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any

import pytest

import app.voice.lesson as voice_lesson_module
from app.config import get_settings
from app.db.base import utcnow
from app.db.models import Subscription, SubscriptionDailyUsage
from app.db.session import session_scope
from app.payments import live_billing
from app.voice.lesson import (
    CLOSE_BILLING_EXHAUSTED,
    MSG_BILLING_EXHAUSTED,
    MSG_BILLING_TICK,
    LessonVoiceHub,
    LessonVoiceSession,
)


@pytest.fixture
def payments_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "subscriptions_enabled", True)
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_testkey")
    monkeypatch.setattr(settings, "bachs_webhook_secret", "whsec_test")
    monkeypatch.setattr(settings, "subscription_price_usd_cents", 2900)
    monkeypatch.setattr(settings, "subscription_period_minutes", 900)
    monkeypatch.setattr(settings, "bachs_subscription_product_id", "")
    return settings


async def _seed_subscription(
    student_id: str,
    *,
    status: str = "active",
    used_seconds: int = 0,
    period_days: int = 30,
) -> None:
    now = utcnow()
    async with session_scope() as db:
        db.add(
            Subscription(
                student_id=student_id,
                bachs_subscription_id=f"sub_{student_id[:8]}",
                status=status,
                amount_usd_cents=2900,
                currency="USD",
                current_period_start=now - timedelta(days=1),
                current_period_end=now + timedelta(days=period_days),
            )
        )
        await db.flush()
        if used_seconds:
            db.add(
                SubscriptionDailyUsage(
                    student_id=student_id,
                    usage_date=now.date(),
                    seconds_used=used_seconds,
                )
            )
        await db.flush()


async def _make_lesson(client, student, auth_headers) -> str:
    response = await client.post(
        "/api/v1/lessons",
        json={"topic": "Billing lesson", "duration_minutes": 30},
        headers=auth_headers(student),
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _used_seconds(student_id: str) -> int:
    from sqlalchemy import select

    async with session_scope() as db:
        row = (
            await db.execute(
                select(SubscriptionDailyUsage).where(
                    SubscriptionDailyUsage.student_id == student_id
                )
            )
        ).scalar_one_or_none()
        return int(row.seconds_used) if row else 0


# ---------------------------------------------------------------------------
# gate decisions
# ---------------------------------------------------------------------------


async def test_begin_consumes_minutes_until_period_limit(
    client, seeded_student, auth_headers, payments_on
):
    # 899 of the 900 monthly minutes already used: exactly one left.
    await _seed_subscription(seeded_student["id"], used_seconds=899 * 60)
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        first = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert first.allowed and first.minute_index == 1 and first.credit_seconds == 0
    assert first.reason == "ok"
    assert first.period_limit_minutes == 900
    assert first.period_seconds_used == 900 * 60
    assert first.period_seconds_remaining == 0
    assert await _used_seconds(seeded_student["id"]) == 900 * 60

    async with session_scope() as db:
        second = await live_billing.charge_next_minute(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert not second.allowed and second.reason == "period_limit"
    assert second.billed_minutes == 1
    assert await _used_seconds(seeded_student["id"]) == 900 * 60


async def test_begin_refused_without_subscription(
    client, seeded_student, auth_headers, payments_on
):
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.enabled and not decision.allowed
    assert decision.reason == "no_subscription"
    assert decision.subscription_status == "none"
    assert await _used_seconds(seeded_student["id"]) == 0


async def test_begin_refused_when_subscription_canceled(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_subscription(seeded_student["id"], status="canceled", period_days=-1)
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.enabled and not decision.allowed
    assert decision.reason == "subscription_expired"


async def test_banked_credit_seconds_are_consumed_before_new_minute(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_subscription(seeded_student["id"])
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        first = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
        assert first.allowed and first.minute_index == 1
        await live_billing.store_billing_credit(
            db, lesson_id, 37,
            student_id=seeded_student["id"], release_seconds=37,
        )
    # The unused 37s went back to today's allowance (60 - 37 = 23 used).
    assert await _used_seconds(seeded_student["id"]) == 23

    async with session_scope() as db:
        resumed = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert resumed.allowed and resumed.credit_seconds == 37
    assert resumed.billed_minutes == 1
    assert await _used_seconds(seeded_student["id"]) == 23

    # Credit cleared: the next tick consumes a fresh minute (23 + 60).
    async with session_scope() as db:
        nxt = await live_billing.charge_next_minute(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert nxt.allowed and nxt.minute_index == 2
    assert await _used_seconds(seeded_student["id"]) == 83


async def test_billing_disabled_allows_without_subscription(
    client, seeded_student, auth_headers, monkeypatch
):
    # Explicitly off: prod .env on this host enables subscriptions, and
    # settings load from that file.
    monkeypatch.setattr(get_settings(), "subscriptions_enabled", False)
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)
    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, get_settings()
        )
    assert not decision.enabled and decision.allowed




# ---------------------------------------------------------------------------
# voice-session billing ticker
# ---------------------------------------------------------------------------


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.close_code: int | None = None
        self.close_reason: str | None = None

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_code = code
        self.close_reason = reason

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("type") == msg_type]


def _billing_session(lesson_id: str, student_id: str, ws: FakeWs, settings) -> LessonVoiceSession:
    session = LessonVoiceSession(
        websocket=ws,
        lesson_id=lesson_id,
        hub=LessonVoiceHub(),
        settings=settings,
    )
    session.student_id = student_id
    session.billing_enabled = True
    session.billing_deadline = time.monotonic() + 0.05
    return session


async def test_voice_billing_loop_ends_session_when_period_minutes_spent(
    client, seeded_student, auth_headers, payments_on, monkeypatch
):
    await _seed_subscription(seeded_student["id"], used_seconds=899 * 60)
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.allowed and decision.minute_index == 1

    ended: dict[str, Any] = {}

    async def fake_end_lesson(db, lesson, reason=None):
        ended["reason"] = reason
        ended["lesson_id"] = lesson.id
        return lesson

    monkeypatch.setattr(voice_lesson_module.lessons_service, "end_lesson", fake_end_lesson)

    ws = FakeWs()
    session = _billing_session(lesson_id, seeded_student["id"], ws, payments_on)
    await asyncio.wait_for(session._billing_loop(), timeout=5)

    exhausted = ws.of_type(MSG_BILLING_EXHAUSTED)
    assert len(exhausted) == 1
    assert exhausted[0]["reason"] == "period_limit"
    assert exhausted[0]["period_limit_minutes"] == 900
    assert exhausted[0]["period_minutes_remaining"] == 0
    assert exhausted[0]["billed_minutes"] == 1
    assert ws.of_type(MSG_BILLING_TICK) == []
    assert ws.close_code == CLOSE_BILLING_EXHAUSTED
    assert ws.close_reason == "period_limit"
    assert ended == {"reason": "subscription_exhausted", "lesson_id": lesson_id}
    assert await _used_seconds(seeded_student["id"]) == 900 * 60


async def test_voice_billing_loop_ticks_and_consumes_next_minute(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_subscription(seeded_student["id"])
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.allowed

    ws = FakeWs()
    session = _billing_session(lesson_id, seeded_student["id"], ws, payments_on)
    task = asyncio.create_task(session._billing_loop())
    try:
        deadline = time.monotonic() + 5
        while not ws.of_type(MSG_BILLING_TICK):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    ticks = ws.of_type(MSG_BILLING_TICK)
    assert ticks[0]["minute_index"] == 2
    assert ticks[0]["period_seconds_used"] == 120
    assert ticks[0]["subscription_status"] == "active"
    assert ws.close_code is None
    assert await _used_seconds(seeded_student["id"]) == 120
