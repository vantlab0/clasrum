from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from app.billing import catalog, payments, wallet
from app.billing.providers import paystack
from app.config import Settings
from app.db.session import session_scope


def _settings(**overrides) -> Settings:
    values = dict(
        paystack_secret_key="sk_test_paystack_secret",
        paystack_webhook_secret="",
        paystack_currency_default="USD",
        wallet_minimum_topup_usd=13,
        wallet_topup_usd_cents_per_hour=1300,
        billing_topup_expiry_days=90,
        paddle_api_key="",
        paddle_webhook_secret="",
        google_play_package_name="",
        google_play_service_account_json="",
        subscriptions_enabled=False,
    )
    values.update(overrides)
    return Settings(**values)


def test_paystack_webhook_signature_valid() -> None:
    settings = _settings()
    payload = b'{"event":"charge.success","data":{"reference":"ref_123"}}'
    sig = hmac.new(settings.paystack_secret_key.encode("utf-8"), payload, hashlib.sha512).hexdigest()
    assert paystack.verify_webhook_signature(payload=payload, signature=sig, settings=settings) is True
    assert paystack.verify_webhook_signature(payload=payload, signature="bad", settings=settings) is False
    assert paystack.verify_webhook_signature(payload=payload, signature=None, settings=settings) is False


def test_paystack_webhook_signature_uses_explicit_webhook_secret() -> None:
    settings = _settings(paystack_webhook_secret="whsec_test")
    payload = b'{"event":"charge.success"}'
    sig = hmac.new(b"whsec_test", payload, hashlib.sha512).hexdigest()
    assert paystack.verify_webhook_signature(payload=payload, signature=sig, settings=settings) is True


@pytest.mark.asyncio
async def test_paystack_catalog_checkout_initializes_usd_transaction(seeded_student, monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_initialize_transaction(**kwargs):
        captured.update(kwargs)
        return {
            "authorization_url": "https://paystack.test/checkout/abc",
            "access_code": "access_123",
            "reference": kwargs["reference"],
            "raw": {},
        }

    monkeypatch.setattr(paystack, "initialize_transaction", fake_initialize_transaction)

    from app.api.billing import CheckoutRequest, billing_checkout

    settings = _settings()
    monkeypatch.setattr("app.api.billing.get_settings", lambda: settings)
    from app.core.rate_limit import reset_rate_limits
    reset_rate_limits()

    student = type("S", (), {"id": seeded_student["id"], "email": seeded_student["email"]})()
    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        result = await billing_checkout(
            CheckoutRequest(product_code="pro", provider="paystack", currency="USD", region="US"),
            student,  # type: ignore[arg-type]
            db,
        )
        # ensure payment record exists
        rows = await payments.history(db, seeded_student["id"], limit=10)

    assert result["provider"] == "paystack"
    assert result["checkout_url"] == "https://paystack.test/checkout/abc"
    assert result["currency"] == "USD"
    assert result["amount_minor"] == 3999
    assert captured["currency"] == "USD"
    assert captured["amount_minor"] == 3999
    assert captured["email"] == seeded_student["email"]
    assert rows
    assert rows[0].status == payments.PAYMENT_PENDING
    assert rows[0].provider == payments.PROVIDER_PAYSTACK


@pytest.mark.asyncio
async def test_wallet_topup_minimum_enforced(seeded_student, monkeypatch) -> None:
    from app.api.billing import WalletTopupRequest, wallet_topup_checkout
    from app.core import errors

    settings = _settings()
    monkeypatch.setattr("app.api.billing.get_settings", lambda: settings)
    from app.core.rate_limit import reset_rate_limits
    reset_rate_limits()
    student = type("S", (), {"id": seeded_student["id"], "email": seeded_student["email"]})()

    async with session_scope() as db:
        with pytest.raises(errors.ApiError) as exc:
            await wallet_topup_checkout(WalletTopupRequest(amount_usd=12.99, currency="USD"), student, db)  # type: ignore[arg-type]
    assert exc.value.status_code in (400, 422)
    assert "Minimum top-up is $13 USD" in exc.value.message


@pytest.mark.asyncio
async def test_wallet_topup_checkout_creates_pending_payment_and_computes_seconds(seeded_student, monkeypatch) -> None:
    async def fake_initialize_transaction(**kwargs):
        return {
            "authorization_url": "https://paystack.test/checkout/topup",
            "access_code": "access_topup",
            "reference": kwargs["reference"],
            "raw": {},
        }

    monkeypatch.setattr(paystack, "initialize_transaction", fake_initialize_transaction)
    from app.api.billing import WalletTopupRequest, wallet_topup_checkout

    settings = _settings()
    monkeypatch.setattr("app.api.billing.get_settings", lambda: settings)
    from app.core.rate_limit import reset_rate_limits
    reset_rate_limits()
    student = type("S", (), {"id": seeded_student["id"], "email": seeded_student["email"]})()

    async with session_scope() as db:
        result = await wallet_topup_checkout(WalletTopupRequest(amount_usd=26, currency="USD"), student, db)  # type: ignore[arg-type]
        rows = await payments.history(db, seeded_student["id"], limit=10)

    assert result["checkout_url"] == "https://paystack.test/checkout/topup"
    assert result["amount_minor"] == 2600
    # $26 at $13/hour = 2 hours = 7200 seconds
    assert result["allowance_seconds"] == 7200
    assert rows[0].kind == "topup"
    assert rows[0].status == payments.PAYMENT_PENDING
    assert rows[0].amount_minor == 2600


@pytest.mark.asyncio
async def test_paystack_webhook_charge_success_is_idempotent_and_credits_wallet(seeded_student, monkeypatch) -> None:
    """A verified charge.success credits the wallet once; duplicates do not double-credit."""
    from app.api.billing import paystack_webhook
    from starlette.requests import Request

    settings = _settings()
    monkeypatch.setattr("app.api.billing.get_settings", lambda: settings)

    reference = "wtopup_test_123"
    # Pre-create pending topup payment
    async with session_scope() as db:
        await payments.record_payment(
            db,
            provider=payments.PROVIDER_PAYSTACK,
            provider_payment_id=reference,
            student_id=seeded_student["id"],
            kind="topup",
            amount_minor=1300,
            currency="USD",
            status=payments.PAYMENT_PENDING,
            plan_code="wallet_topup_custom",
            checkout_reference=reference,
            idempotency_key=f"paystack:init:{reference}",
            detail={"allowance_seconds": 3600, "amount_usd": 13.0, "pricing_cents_per_hour": 1300, "source": "wallet_topup"},
        )

    async def fake_verify_transaction(*, settings, reference):
        return {"status": "success", "amount": 1300, "currency": "USD", "reference": reference, "paid_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr(paystack, "verify_transaction", fake_verify_transaction)

    event = {"event": "charge.success", "data": {"reference": reference, "amount": 1300, "currency": "USD", "status": "success"}}
    raw = json.dumps(event).encode("utf-8")
    sig = hmac.new(settings.paystack_secret_key.encode("utf-8"), raw, hashlib.sha512).hexdigest()

    def make_request(body: bytes, signature: str) -> Request:
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        scope = {"type": "http", "method": "POST", "path": "/webhooks/paystack", "headers": [(b"x-paystack-signature", signature.encode("utf-8"))]}
        return Request(scope, receive)

    async with session_scope() as db:
        resp1 = await paystack_webhook(make_request(raw, sig), db)
        resp2 = await paystack_webhook(make_request(raw, sig), db)
        assert resp1.status_code == 200
        assert resp2.status_code == 200
        summary = await wallet.wallet_summary(db, seeded_student["id"])
        rows = await payments.history(db, seeded_student["id"], limit=10)

    assert summary.total_seconds == 3600
    assert len([r for r in rows if r.provider_payment_id == reference]) == 1
    assert rows[0].status == payments.PAYMENT_PAID
