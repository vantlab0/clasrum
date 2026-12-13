"""Per-minute live-tutorial billing: gate decisions + hub ticker behavior.

The hub ticker test uses the same in-process fake socket convention as the
other realtime tests; lesson ending is stubbed at the lessons-service
boundary so graph persistence is not involved.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

import app.realtime.hub as hub_module
from app.config import get_settings
from app.db.models import Wallet, WalletTransaction
from app.db.session import session_scope
from app.payments import live_billing
from app.realtime.hub import (
    CLOSE_BILLING_EXHAUSTED,
    MSG_BILLING_EXHAUSTED,
    MSG_BILLING_TICK,
    LessonRealtimeHub,
    LessonSocket,
)


@pytest.fixture
def payments_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "wallet_payments_enabled", True)
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_testkey")
    monkeypatch.setattr(settings, "bachs_webhook_secret", "whsec_test")
    monkeypatch.setattr(settings, "live_tutorial_price_per_minute_ngn", "35.00")
    return settings


async def _seed_wallet(student_id: str, kobo: int) -> None:
    async with session_scope() as db:
        db.add(Wallet(student_id=student_id, currency="NGN", balance_kobo=kobo))
        await db.flush()
        if kobo:
            db.add(
                WalletTransaction(
                    student_id=student_id,
                    type="adjustment",
                    amount_kobo=kobo,
                    balance_after_kobo=kobo,
                    reference="test-seed",
                    detail={"currency": "NGN"},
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


async def _balance(student_id: str) -> int:
    from sqlalchemy import select

    async with session_scope() as db:
        wallet = (
            await db.execute(select(Wallet).where(Wallet.student_id == student_id))
        ).scalar_one()
        return wallet.balance_kobo


async def _minute_debits(student_id: str) -> list[WalletTransaction]:
    from sqlalchemy import select

    async with session_scope() as db:
        rows = (
            await db.execute(
                select(WalletTransaction)
                .where(
                    WalletTransaction.student_id == student_id,
                    WalletTransaction.type == "lesson_minute_debit",
                )
                .order_by(WalletTransaction.created_at)
            )
        ).scalars().all()
        return list(rows)


# ---------------------------------------------------------------------------
# gate decisions
# ---------------------------------------------------------------------------


async def test_begin_debits_first_minute_and_ticks_prepay_next(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_wallet(seeded_student["id"], 7000)  # exactly 2 minutes
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        first = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert first.allowed and first.minute_index == 1 and first.credit_seconds == 0
    assert first.balance_kobo == 3500

    async with session_scope() as db:
        second = await live_billing.charge_next_minute(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert second.allowed and second.minute_index == 2
    assert second.balance_kobo == 0

    async with session_scope() as db:
        third = await live_billing.charge_next_minute(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert not third.allowed and third.billed_minutes == 2

    debits = await _minute_debits(seeded_student["id"])
    assert [d.reference for d in debits] == [
        f"lesson:{lesson_id}:minute:1",
        f"lesson:{lesson_id}:minute:2",
    ]
    assert all(d.amount_kobo == -3500 for d in debits)


async def test_begin_refused_when_balance_cannot_cover_one_minute(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_wallet(seeded_student["id"], 3499)  # 1 kobo short
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.enabled and not decision.allowed
    assert decision.balance_kobo == 3499
    assert await _minute_debits(seeded_student["id"]) == []


async def test_banked_credit_seconds_are_consumed_before_debiting(
    client, seeded_student, auth_headers, payments_on
):
    await _seed_wallet(seeded_student["id"], 3500)  # 1 minute
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        first = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
        assert first.allowed and first.minute_index == 1
        await live_billing.store_billing_credit(db, lesson_id, 37)

    # Balance is now zero, but the banked 37s let the next session start.
    async with session_scope() as db:
        resumed = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert resumed.allowed and resumed.credit_seconds == 37
    assert resumed.billed_minutes == 1
    assert len(await _minute_debits(seeded_student["id"])) == 1

    # Credit is cleared: the following tick needs money the wallet lacks.
    async with session_scope() as db:
        nxt = await live_billing.charge_next_minute(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert not nxt.allowed


async def test_billing_disabled_allows_without_debit(client, seeded_student, auth_headers):
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)
    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, get_settings()
        )
    assert not decision.enabled and decision.allowed
    assert await _minute_debits(seeded_student["id"]) == []


# ---------------------------------------------------------------------------
# hub ticker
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


async def test_hub_billing_loop_ends_session_when_minute_unaffordable(
    client, seeded_student, auth_headers, payments_on, monkeypatch
):
    await _seed_wallet(seeded_student["id"], 3500)  # exactly one minute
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

    monkeypatch.setattr(hub_module.lessons_service, "end_lesson", fake_end_lesson)

    hub = LessonRealtimeHub()
    socket = LessonSocket(
        websocket=FakeWs(),
        lesson_id=lesson_id,
        student_id=seeded_student["id"],
        lease_id="lease-billing",
        billing_enabled=True,
        billing_price_kobo=3500,
        billing_deadline=time.monotonic() + 0.05,
    )

    await asyncio.wait_for(hub._billing_loop(socket), timeout=5)

    exhausted = socket.websocket.of_type(MSG_BILLING_EXHAUSTED)
    assert len(exhausted) == 1
    assert exhausted[0]["balance_ngn"] == "0.00"
    assert exhausted[0]["price_per_minute_ngn"] == "35.00"
    assert exhausted[0]["billed_minutes"] == 1
    assert socket.websocket.of_type(MSG_BILLING_TICK) == []
    assert socket.websocket.close_code == CLOSE_BILLING_EXHAUSTED
    assert socket.websocket.close_reason == "wallet_exhausted"
    assert ended == {"reason": "wallet_exhausted", "lesson_id": lesson_id}
    assert await _balance(seeded_student["id"]) == 0
    assert len(await _minute_debits(seeded_student["id"])) == 1


async def test_hub_billing_loop_ticks_and_charges_next_minute(
    client, seeded_student, auth_headers, payments_on, monkeypatch
):
    await _seed_wallet(seeded_student["id"], 10500)  # three minutes
    lesson_id = await _make_lesson(client, seeded_student, auth_headers)

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, payments_on
        )
    assert decision.allowed

    hub = LessonRealtimeHub()
    socket = LessonSocket(
        websocket=FakeWs(),
        lesson_id=lesson_id,
        student_id=seeded_student["id"],
        lease_id="lease-billing-2",
        billing_enabled=True,
        billing_price_kobo=3500,
        billing_deadline=time.monotonic() + 0.05,
    )
    task = asyncio.create_task(hub._billing_loop(socket))
    try:
        # Wait for the prepaid second minute tick, then stop before the third.
        deadline = time.monotonic() + 5
        while not socket.websocket.of_type(MSG_BILLING_TICK):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    ticks = socket.websocket.of_type(MSG_BILLING_TICK)
    assert ticks[0]["minute_index"] == 2
    assert ticks[0]["balance_ngn"] == "35.00"
    assert socket.websocket.close_code is None
    assert len(await _minute_debits(seeded_student["id"])) == 2
