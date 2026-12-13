"""Wallet + Bachs bank-transfer checkout top-ups (Option C).

Bachs itself is faked at the client boundary; webhook signatures are real
HMACs computed the way Bachs computes them, so verification is exercised
end to end without any network or keys.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest

from app.config import get_settings
from app.payments.money import format_kobo, parse_ngn_to_kobo

SECRET = "whsec_test_secret_for_wallet_tests"


@pytest.fixture
def payments_on(monkeypatch):
    """Enable wallet payments with a fake Bachs checkout client."""
    settings = get_settings()
    monkeypatch.setattr(settings, "wallet_payments_enabled", True)
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_testkey")
    monkeypatch.setattr(settings, "bachs_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "live_tutorial_price_per_minute_ngn", "35.00")
    monkeypatch.setattr(settings, "bachs_checkout_success_url", "")
    monkeypatch.setattr(settings, "bachs_checkout_cancel_url", "")

    calls = {}

    async def fake_checkout(self, **kwargs):
        calls.update(kwargs)
        return {
            "checkout_id": "chk_test123",
            "checkout_url": "https://checkout.bachs.io/c/test123",
            "status": "open",
            "expires_at": "2099-01-01T00:00:00.000Z",
            "reference": kwargs["reference"],
        }

    monkeypatch.setattr(
        "app.payments.bachs_client.BachsClient.create_bank_transfer_checkout",
        fake_checkout,
    )
    return calls


async def _seed_wallet(student_id: str, kobo: int) -> None:
    from app.db.models import Wallet, WalletTransaction
    from app.db.session import session_scope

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


def _signed_headers(raw: bytes, secret: str = SECRET, timestamp: int | None = None) -> dict:
    ts = timestamp or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return {"X-Bachs-Signature-V2": f"t={ts},v1={sig}", "Content-Type": "application/json"}


def _collection_event(reference: str, *, event_id: str = "evt_1", charge_id: str = "ch_1") -> bytes:
    payload = {
        "id": event_id,
        "type": "collection.succeeded",
        "created_at": "2026-12-13T10:00:00.000Z",
        "organization_id": "acct_test",
        "data": {
            "charge_id": charge_id,
            "checkout_id": "chk_test123",
            "reference": reference,
            "status": "SUCCEEDED",
            "amount": "500.00",
            "currency": "NGN",
            "settlement_amount": "492.50",
            "settlement_currency": "NGN",
            "processing_fee": "7.50",
            "processing_fee_currency": "NGN",
            "fee_bearer": "merchant",
            "customer": {"id": None},
            "payment_method_details": {
                "type": "bank_transfer",
                "bank_transfer": {
                    "sender_name": "Test Student",
                    "virtual_account": {
                        "id": None,
                        "account_number": "9900000000",
                        "bank_name": "Nombank MFB",
                        "type": "one_time",
                        "expires_at": "2099-01-01T00:00:00.000Z",
                    },
                },
            },
            "metadata": {},
        },
    }
    return json.dumps(payload).encode()


# ---------------------------------------------------------------------------
# money helpers
# ---------------------------------------------------------------------------


def test_money_round_trip_and_validation():
    assert parse_ngn_to_kobo("200.00") == 20000
    assert parse_ngn_to_kobo("0.10") == 10
    assert format_kobo(20000) == "200.00"
    assert format_kobo(-250) == "-2.50"
    with pytest.raises(ValueError):
        parse_ngn_to_kobo("10.005")
    with pytest.raises(ValueError):
        parse_ngn_to_kobo("not-a-number")


# ---------------------------------------------------------------------------
# disabled by default: existing behaviour is untouched
# ---------------------------------------------------------------------------


async def test_payments_disabled_overview_and_free_lesson(client, seeded_student, auth_headers):
    response = await client.get("/api/v1/wallet/overview", headers=auth_headers(seeded_student))
    assert response.status_code == 200
    body = response.json()
    assert body["payments_enabled"] is False
    assert body["balance_ngn"] == "0.00"
    assert body["price_per_minute_ngn"] == "35.00"
    assert body["lesson_price_ngn"] == "35.00"

    lesson = await client.post(
        "/api/v1/lessons",
        json={"topic": "Free when payments off", "duration_minutes": 20},
        headers=auth_headers(seeded_student),
    )
    assert lesson.status_code == 200, lesson.text


async def test_topup_refused_while_payments_off(client, seeded_student, auth_headers):
    response = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "payments_unavailable"


# ---------------------------------------------------------------------------
# enabled: lesson charging
# ---------------------------------------------------------------------------


async def test_lesson_creation_is_free_billing_starts_at_live_session(
    client, seeded_student, auth_headers, payments_on
):
    """Per-minute billing replaced the flat creation charge: creating a
    lesson never debits (even with an empty wallet); the live-session
    gate in app.payments.live_billing is where minutes are prepaid."""
    await _seed_wallet(seeded_student["id"], 50000)  # NGN 500.00

    created = await client.post(
        "/api/v1/lessons",
        json={"topic": "Created but not yet live", "duration_minutes": 20},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text

    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "500.00"
    assert overview.json()["price_per_minute_ngn"] == "35.00"


# ---------------------------------------------------------------------------
# enabled: top-up creation + webhook crediting
# ---------------------------------------------------------------------------


async def test_create_topup_calls_bachs_bank_transfer_checkout(
    client, seeded_student, auth_headers, payments_on
):
    response = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "pending"
    assert body["amount_ngn"] == "500.00"
    assert body["checkout_url"] == "https://checkout.bachs.io/c/test123"
    assert body["checkout_id"] == "chk_test123"

    assert payments_on["amount_kobo"] == 50000
    assert payments_on["reference"] == body["reference"]
    assert payments_on["customer_email"] == seeded_student["email"]


async def test_topup_amount_below_bachs_minimum_rejected(
    client, seeded_student, auth_headers, payments_on
):
    response = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "50.00"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 422


async def test_webhook_credits_settlement_once_and_replay_is_safe(
    client, seeded_student, auth_headers, payments_on
):
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text
    reference = created.json()["reference"]
    topup_id = created.json()["id"]

    raw = _collection_event(reference)
    headers = _signed_headers(raw)
    first = await client.post("/api/v1/webhooks/bachs", content=raw, headers=headers)
    assert first.status_code == 200, first.text

    topup = await client.get(
        f"/api/v1/wallet/topups/{topup_id}", headers=auth_headers(seeded_student)
    )
    assert topup.json()["status"] == "credited"
    assert topup.json()["credited_amount_ngn"] == "492.50"

    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "492.50"

    # Exact replay (same event id): acknowledged, not double-credited.
    replay = await client.post("/api/v1/webhooks/bachs", content=raw, headers=headers)
    assert replay.status_code == 200
    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "492.50"

    # A different event for the same charge must not double-credit either.
    raw2 = _collection_event(reference, event_id="evt_2")
    second = await client.post(
        "/api/v1/webhooks/bachs", content=raw2, headers=_signed_headers(raw2)
    )
    assert second.status_code == 200
    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "492.50"


async def test_webhook_rejects_bad_signature_and_stale_timestamp(
    client, seeded_student, auth_headers, payments_on
):
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200
    raw = _collection_event(created.json()["reference"], event_id="evt_bad")

    bad = await client.post(
        "/api/v1/webhooks/bachs", content=raw, headers=_signed_headers(raw, secret="wrong")
    )
    assert bad.status_code == 400

    stale = await client.post(
        "/api/v1/webhooks/bachs",
        content=raw,
        headers=_signed_headers(raw, timestamp=int(time.time()) - 10_000),
    )
    assert stale.status_code == 400

    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "0.00"


async def test_webhook_unknown_reference_credits_nobody(
    client, seeded_student, auth_headers, payments_on
):
    raw = _collection_event("clasrum-topup-does-not-exist", event_id="evt_unknown")
    response = await client.post(
        "/api/v1/webhooks/bachs", content=raw, headers=_signed_headers(raw)
    )
    assert response.status_code == 200
    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "0.00"


async def test_checkout_completed_alone_does_not_credit(
    client, seeded_student, auth_headers, payments_on
):
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200
    payload = {
        "id": "evt_checkout",
        "type": "checkout.completed",
        "data": {"checkout_id": "chk_test123", "reference": created.json()["reference"]},
    }
    raw = json.dumps(payload).encode()
    response = await client.post(
        "/api/v1/webhooks/bachs", content=raw, headers=_signed_headers(raw)
    )
    assert response.status_code == 200
    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    assert overview.json()["balance_ngn"] == "0.00"


async def test_topup_ownership_enforced(client, seeded_student, other_student, auth_headers, payments_on):
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200
    response = await client.get(
        f"/api/v1/wallet/topups/{created.json()['id']}",
        headers=auth_headers(other_student),
    )
    assert response.status_code == 403


async def test_credited_wallet_then_live_minute_debit(client, seeded_student, auth_headers, payments_on):
    created = await client.post(
        "/api/v1/wallet/topups",
        json={"amount_ngn": "500.00"},
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200
    raw = _collection_event(created.json()["reference"], event_id="evt_credit_first")
    webhook = await client.post(
        "/api/v1/webhooks/bachs", content=raw, headers=_signed_headers(raw)
    )
    assert webhook.status_code == 200

    lesson = await client.post(
        "/api/v1/lessons",
        json={"topic": "Funded by top-up", "duration_minutes": 20},
        headers=auth_headers(seeded_student),
    )
    assert lesson.status_code == 200, lesson.text

    # Creation is free; going live prepays the first minute (NGN 35).
    from app.db.session import session_scope
    from app.payments import live_billing

    async with session_scope() as db:
        decision = await live_billing.begin_live_billing(
            db, seeded_student["id"], lesson.json()["id"], get_settings()
        )
    assert decision.allowed and decision.minute_index == 1

    overview = await client.get(
        "/api/v1/wallet/overview", headers=auth_headers(seeded_student)
    )
    # 492.50 settled - 35.00 first minute = 457.50
    assert overview.json()["balance_ngn"] == "457.50"
