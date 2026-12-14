"""US-market USD wallet pool + 18+ registration gate.

Bachs USD checkout uses pricing.currency=USD with the USD_CARD corridor
(Bachs docs); the webhook credits the USD pool only when settlement
currency matches the top-up currency. Live billing prefers the USD pool
when it covers a minute, falling back to NGN.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest

from app.config import get_settings
from app.db.models import Lesson, Wallet
from app.db.session import session_scope
from app.payments import live_billing
from app.payments import service as wallet_service

SECRET = "whsec_test_secret_for_usd_tests"


@pytest.fixture
def payments_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "wallet_payments_enabled", True)
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_testkey")
    monkeypatch.setattr(settings, "bachs_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "live_tutorial_price_per_minute_ngn", "35.00")
    monkeypatch.setattr(settings, "live_tutorial_price_per_minute_usd_cents", 25)
    monkeypatch.setattr(settings, "bachs_checkout_success_url", "")
    monkeypatch.setattr(settings, "bachs_checkout_cancel_url", "")
    monkeypatch.setattr(settings, "registration_disabled", False)
    calls: dict = {}

    async def fake_usd_checkout(self, **kwargs):
        calls["usd"] = kwargs
        return {
            "checkout_id": "chk_usd123",
            "checkout_url": "https://checkout.bachs.io/c/usd123",
            "expires_at": "2099-01-01T00:00:00.000Z",
            "reference": kwargs["reference"],
        }

    async def fake_ngn_checkout(self, **kwargs):
        calls["ngn"] = kwargs
        return {
            "checkout_id": "chk_ngn123",
            "checkout_url": "https://checkout.bachs.io/c/ngn123",
            "expires_at": "2099-01-01T00:00:00.000Z",
            "reference": kwargs["reference"],
        }

    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.create_usd_card_checkout",
        fake_usd_checkout,
    )
    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.create_bank_transfer_checkout",
        fake_ngn_checkout,
    )
    return calls


def _sign(body: bytes, secret: str = SECRET) -> str:
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _signed_headers(raw: bytes) -> dict:
    return {
        "X-Bachs-Signature-V2": _sign(raw),
        "Content-Type": "application/json",
    }


async def _make_lesson(student_id: str) -> str:
    async with session_scope() as db:
        lesson = Lesson(
            student_id=student_id, topic="Solids", subject="Math",
            learning_level="high_school", duration_minutes=30, status="live",
        )
        db.add(lesson)
        await db.flush()
        return lesson.id


@pytest.mark.asyncio
async def test_usd_topup_creates_usd_card_checkout(
    client, seeded_student, auth_headers, payments_on
) -> None:
    response = await client.post(
        "/api/v1/wallet/topups",
        json={"currency": "USD", "amount_usd": "25.00"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["currency"] == "USD"
    assert body["amount_usd"] == "25.00"
    assert payments_on["usd"]["amount_cents"] == 2500


@pytest.mark.asyncio
async def test_usd_webhook_credits_usd_pool(
    client, seeded_student, auth_headers, payments_on
) -> None:
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"currency": "USD", "amount_usd": "25.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text
    reference = created.json()["reference"]
    event = {
        "id": "evt_usd_1",
        "type": "collection.succeeded",
        "data": {
            "checkout_id": "chk_usd123",
            "charge_id": "ch_usd_1",
            "reference": reference,
            "status": "SUCCEEDED",
            "currency": "USD",
            "settlement_currency": "USD",
            "settlement_amount": "25.00",
            "processing_fee": "0.75",
        },
    }
    raw = json.dumps(event).encode()
    wh = await client.post(
        "/api/v1/webhooks/bachs",
        content=raw,
        headers=_signed_headers(raw),
    )
    assert wh.status_code in (200, 201, 204), wh.text
    async with session_scope() as db:
        wallet = await wallet_service.ensure_wallet(db, seeded_student["id"])
        assert wallet.balance_usd_cents == 2500
        assert wallet.balance_kobo == 0
    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_usd"] == "25.00"
    assert overview.json()["price_per_minute_usd_cents"] == 25


@pytest.mark.asyncio
async def test_live_billing_prefers_usd_pool(
    seeded_student, payments_on
) -> None:
    lesson_id = await _make_lesson(seeded_student["id"])
    async with session_scope() as db:
        db.add(Wallet(
            student_id=seeded_student["id"], currency="NGN",
            balance_kobo=10_000, balance_usd_cents=100,
        ))
        await db.flush()
    settings = get_settings()
    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, settings
        )
        await db.commit()
    assert decision.allowed is True
    assert decision.currency == "USD"
    assert decision.price_minor == 25
    async with session_scope() as db:
        wallet = await wallet_service.ensure_wallet(db, seeded_student["id"])
        assert wallet.balance_usd_cents == 75  # one USD minute debited
        assert wallet.balance_kobo == 10_000  # NGN pool untouched


@pytest.mark.asyncio
async def test_live_billing_falls_back_to_ngn_when_usd_short(
    seeded_student, payments_on
) -> None:
    lesson_id = await _make_lesson(seeded_student["id"])
    async with session_scope() as db:
        db.add(Wallet(
            student_id=seeded_student["id"], currency="NGN",
            balance_kobo=10_000, balance_usd_cents=10,
        ))
        await db.flush()
    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson_id, get_settings()
        )
        await db.commit()
    assert decision.allowed is True
    assert decision.currency == "NGN"
    async with session_scope() as db:
        wallet = await wallet_service.ensure_wallet(db, seeded_student["id"])
        assert wallet.balance_usd_cents == 10
        assert wallet.balance_kobo == 10_000 - 3500


@pytest.mark.asyncio
async def test_register_rejects_under_18(client, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "registration_disabled", False)
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "young@example.com",
            "password": "classroom123",
            "display_name": "Young Student",
            "birth_date": "2015-01-01",
        },
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_register_requires_birth_date(client, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "registration_disabled", False)
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "nodob@example.com",
            "password": "classroom123",
            "display_name": "No Dob",
        },
    )
    assert response.status_code == 422
