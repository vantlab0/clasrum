"""Bachs subscription flow: product/checkout creation, webhook-granted
access, cancel-at-period-end, and the overview DTO.

Bachs itself is faked at the client boundary; webhook signatures are real
(via the shared test secret), mirroring test_wallet's conventions.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import timedelta

import pytest

from app.config import get_settings
from app.db.base import utcnow
from app.db.models import KvConfig, Subscription
from app.db.session import session_scope

SECRET = "whsec_test_secret_for_subscription_tests"


@pytest.fixture
def payments_on(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "subscriptions_enabled", True)
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_testkey")
    monkeypatch.setattr(settings, "bachs_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "subscription_price_usd_cents", 2900)
    monkeypatch.setattr(settings, "subscription_period_minutes", 900)
    monkeypatch.setattr(settings, "bachs_subscription_product_id", "")
    monkeypatch.setattr(settings, "bachs_checkout_success_url", "")
    monkeypatch.setattr(settings, "bachs_checkout_cancel_url", "")
    monkeypatch.setattr(settings, "registration_disabled", False)
    calls: dict = {"product": [], "checkout": [], "cancel": []}

    async def fake_create_product(self, **kwargs):
        calls["product"].append(kwargs)
        return {"id": "prod_sub123", "name": kwargs["name"]}

    async def fake_create_checkout(self, **kwargs):
        calls["checkout"].append(kwargs)
        return {
            "checkout_id": "chk_sub123",
            "checkout_url": "https://checkout.bachs.io/c/sub123",
            "status": "open",
            "reference": kwargs["reference"],
        }

    async def fake_cancel(self, **kwargs):
        calls["cancel"].append(kwargs)
        return {"status": "active", "cancel_at_period_end": True}

    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.create_subscription_product",
        fake_create_product,
    )
    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.create_subscription_checkout",
        fake_create_checkout,
    )
    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.cancel_subscription",
        fake_cancel,
    )
    return calls


def _signed_headers(raw: bytes) -> dict:
    ts = str(int(time.time()))
    sig = hmac.new(SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return {
        "X-Bachs-Signature-V2": f"t={ts},v1={sig}",
        "Content-Type": "application/json",
    }


async def _post_event(client, event: dict) -> int:
    raw = json.dumps(event).encode()
    wh = await client.post(
        "/api/v1/webhooks/bachs", content=raw, headers=_signed_headers(raw)
    )
    return wh.status_code


def _subscription_event(student, *, status="active", event_type="customer.subscription.created",
                        period_end_days=29, cancel_at_period_end=False) -> dict:
    now = utcnow()
    return {
        "id": f"evt_{event_type}_{status}_{cancel_at_period_end}_{int(now.timestamp())}",
        "type": event_type,
        "data": {
            "subscription_id": "sub_123",
            "customer": {
                "customer_id": "cust_123",
                "email": student["email"],
                "name": student["display_name"],
            },
            "product_id": "prod_sub123",
            "status": status,
            "currency": "USD",
            "amount": "29.00",
            "current_period_start": (now - timedelta(days=1)).isoformat(),
            "current_period_end": (now + timedelta(days=period_end_days)).isoformat(),
            "next_billed_at": (now + timedelta(days=period_end_days)).isoformat(),
            "trial_end": None,
            "cancel_at_period_end": cancel_at_period_end,
            "canceled_at": None,
            "metadata": {"student_id": student["id"], "source": "clasrum_subscription"},
        },
    }


@pytest.mark.asyncio
async def test_checkout_creates_product_once_and_reuses_it(
    client, seeded_student, auth_headers, payments_on
) -> None:
    first = await client.post(
        "/api/v1/subscription/checkout", headers=auth_headers(seeded_student)
    )
    assert first.status_code == 200, first.text
    assert first.json()["checkout_url"] == "https://checkout.bachs.io/c/sub123"
    assert payments_on["product"][0]["amount_decimal"] == "29.00"
    assert payments_on["checkout"][0]["product_id"] == "prod_sub123"
    assert payments_on["checkout"][0]["student_id"] == seeded_student["id"]

    second = await client.post(
        "/api/v1/subscription/checkout", headers=auth_headers(seeded_student)
    )
    assert second.status_code == 200, second.text
    assert len(payments_on["product"]) == 1  # persisted, not recreated
    async with session_scope() as db:
        from sqlalchemy import select

        row = (
            await db.execute(select(KvConfig).where(KvConfig.key == "bachs_subscription_product_id"))
        ).scalar_one()
        assert row.value == "prod_sub123"


@pytest.mark.asyncio
async def test_webhook_created_grants_access_and_overview(
    client, seeded_student, auth_headers, payments_on
) -> None:
    status = await _post_event(
        client, _subscription_event(seeded_student)
    )
    assert status in (200, 201, 204)
    overview = await client.get(
        "/api/v1/subscription/overview", headers=auth_headers(seeded_student)
    )
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["status"] == "active"
    assert body["entitled"] is True
    assert body["price_usd"] == "29.00"
    assert body["price_usd_cents"] == 2900
    assert body["period_minutes_limit"] == 900
    assert body["period_seconds_limit"] == 54000
    assert body["period_minutes_remaining"] == 900
    assert body["current_period_end"] is not None

    # Replay is safe (dedupe by event id).
    event = _subscription_event(seeded_student)
    assert await _post_event(client, event) in (200, 201, 204)
    assert await _post_event(client, event) in (200, 201, 204)


@pytest.mark.asyncio
async def test_webhook_deleted_revokes_access(
    client, seeded_student, auth_headers, payments_on
) -> None:
    assert await _post_event(client, _subscription_event(seeded_student)) in (200, 201, 204)
    deleted = _subscription_event(
        seeded_student, status="canceled",
        event_type="customer.subscription.deleted", period_end_days=-1,
    )
    assert await _post_event(client, deleted) in (200, 201, 204)
    overview = await client.get(
        "/api/v1/subscription/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["status"] == "canceled"
    assert overview.json()["entitled"] is False


@pytest.mark.asyncio
async def test_invoice_paid_extends_period_and_reactivates(
    client, seeded_student, auth_headers, payments_on
) -> None:
    now = utcnow()
    async with session_scope() as db:
        db.add(
            Subscription(
                student_id=seeded_student["id"],
                bachs_subscription_id="sub_123",
                status="past_due",
                amount_usd_cents=2900,
                currency="USD",
                current_period_start=now - timedelta(days=31),
                current_period_end=now - timedelta(days=1),
            )
        )
        await db.flush()
    event = {
        "id": f"evt_invoice_paid_{int(now.timestamp())}",
        "type": "invoice.paid",
        "data": {
            "invoice_id": "inv_123",
            "subscription": {"subscription_id": "sub_123"},
            "customer": {"customer_id": "cust_123", "email": seeded_student["email"]},
            "status": "paid",
            "currency": "USD",
            "total": "29.00",
            "period_start": now.isoformat(),
            "period_end": (now + timedelta(days=30)).isoformat(),
        },
    }
    assert await _post_event(client, event) in (200, 201, 204)
    overview = await client.get(
        "/api/v1/subscription/overview", headers=auth_headers(seeded_student)
    )
    body = overview.json()
    assert body["status"] == "active"
    assert body["entitled"] is True


@pytest.mark.asyncio
async def test_cancel_endpoint_schedules_period_end_cancel(
    client, seeded_student, auth_headers, payments_on
) -> None:
    assert await _post_event(client, _subscription_event(seeded_student)) in (200, 201, 204)
    response = await client.post(
        "/api/v1/subscription/cancel", headers=auth_headers(seeded_student)
    )
    assert response.status_code == 200, response.text
    assert payments_on["cancel"][0]["subscription_id"] == "sub_123"
    body = response.json()
    assert body["cancel_at_period_end"] is True
    assert body["entitled"] is True  # access continues until period end


@pytest.mark.asyncio
async def test_checkout_conflicts_when_already_subscribed(
    client, seeded_student, auth_headers, payments_on
) -> None:
    assert await _post_event(client, _subscription_event(seeded_student)) in (200, 201, 204)
    response = await client.post(
        "/api/v1/subscription/checkout", headers=auth_headers(seeded_student)
    )
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_overview_without_subscription(
    client, seeded_student, auth_headers, payments_on
) -> None:
    overview = await client.get(
        "/api/v1/subscription/overview", headers=auth_headers(seeded_student)
    )
    body = overview.json()
    assert body["status"] == "none"
    assert body["entitled"] is False
    assert body["price_usd"] == "29.00"
    assert body["period_minutes_remaining"] == 900
