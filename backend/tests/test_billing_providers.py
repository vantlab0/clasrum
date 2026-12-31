"""Paddle signature/reconciliation and Google Play verification plumbing."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import timedelta

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.billing import catalog, payments, subscriptions, wallet
from app.billing.providers import google_play, paddle
from app.config import Settings
from app.db.base import utcnow
from app.db.billing_models import BillingPrice, BillingProduct
from app.db.session import session_scope


def _settings(**overrides) -> Settings:
    values = dict(
        paddle_webhook_secret="whsec_test",
        paddle_api_key="pdl_test",
        google_play_package_name="com.clasrum.app",
        google_play_service_account_json="{}",
        google_play_rtdn_secret="rtdn_test",
    )
    values.update(overrides)
    return Settings(**values)


def _paddle_signature(secret: str, body: bytes, ts: int) -> str:
    digest = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"ts={ts};h1={digest}"


def test_paddle_signature_verification() -> None:
    body = b'{"event_id":"ntf_1"}'
    ts = 1_800_000_000
    header = _paddle_signature("whsec_test", body, ts)
    assert paddle.verify_paddle_signature(body, header, "whsec_test", now=ts)
    assert not paddle.verify_paddle_signature(body, header, "whsec_other", now=ts)
    assert not paddle.verify_paddle_signature(body, header, "whsec_test", now=ts + 9999)
    assert not paddle.verify_paddle_signature(body, "garbage", "whsec_test", now=ts)
    assert not paddle.verify_paddle_signature(body, header, "", now=ts)


async def test_paddle_transaction_grants_tutoring_time(
    seeded_student, monkeypatch
) -> None:
    settings = _settings()
    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        product = await catalog.get_product_by_code(db, "hour_single")
        assert product is not None
        db.add(
            BillingPrice(
                product_id=product.id,
                provider="paddle",
                currency="USD",
                region="US",
                price_minor=1299,
                provider_price_id="pri_hour_usd",
                tax_inclusive=False,
                active=True,
            )
        )
        await db.flush()
        event = {
            "event_id": "ntf_txn_1",
            "event_type": "transaction.completed",
            "data": {
                "id": "txn_1",
                "status": "completed",
                "currency_code": "USD",
                "custom_data": {"student_id": seeded_student["id"]},
                "details": {"totals": {"total": 1299, "tax": 100, "subtotal": 1199}},
                "items": [{"price_id": "pri_hour_usd"}],
            },
        }
        outcome = await paddle.process_paddle_event(db, event, settings)
        summary = await wallet.wallet_summary(db, seeded_student["id"])
        history = await payments.history(db, seeded_student["id"])
    assert outcome == "ok", outcome
    assert summary.prepaid_seconds == 3600
    assert len(history) == 1
    assert history[0].amount_minor == 1299
    assert history[0].tax_minor == 100
    assert history[0].currency == "USD"


async def test_paddle_duplicate_webhook_grants_once(seeded_student) -> None:
    settings = _settings()
    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        product = await catalog.get_product_by_code(db, "hour_single")
        db.add(
            BillingPrice(
                product_id=product.id, provider="paddle", currency="USD", region="US",
                price_minor=1299, provider_price_id="pri_dup", tax_inclusive=False, active=True,
            )
        )
        await db.flush()
        event = {
            "event_id": "ntf_dup",
            "event_type": "transaction.completed",
            "data": {
                "id": "txn_dup", "status": "completed", "currency_code": "USD",
                "custom_data": {"student_id": seeded_student["id"]},
                "details": {"totals": {"total": 1299, "tax": 0}},
                "items": [{"price_id": "pri_dup"}],
            },
        }
        await paddle.process_paddle_event(db, event, settings)
        second = await paddle.process_paddle_event(db, event, settings)
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert second == "duplicate"
    assert summary.prepaid_seconds == 3600


def test_google_assertion_is_a_valid_rs256_jwt() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    account = {
        "client_email": "billing@example.iam.gserviceaccount.com",
        "private_key": pem,
        "token_uri": google_play.OAUTH_TOKEN_URI,
    }
    assertion = google_play.build_assertion(account, now=1_800_000_000)
    header_b64, claims_b64, signature_b64 = assertion.split(".")
    def decode(part: str) -> dict:
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    assert decode(header_b64)["alg"] == "RS256"
    claims = decode(claims_b64)
    assert claims["iss"] == account["client_email"]
    assert claims["scope"] == google_play.SCOPE
    assert claims["aud"] == google_play.OAUTH_TOKEN_URI
    key.public_key().verify(
        base64.urlsafe_b64decode(signature_b64 + "=" * (-len(signature_b64) % 4)),
        f"{header_b64}.{claims_b64}".encode(),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_rtdn_message_decoding_and_secret() -> None:
    notification = {
        "packageName": "com.clasrum.app",
        "subscriptionNotification": {"purchaseToken": "tok", "subscriptionId": "student"},
    }
    body = {"message": {"data": base64.b64encode(json.dumps(notification).encode()).decode()}}
    assert google_play.decode_rtdn_message(body) == notification
    assert google_play.decode_rtdn_message({"message": {"data": "not-base64!"}}) is None
    settings = _settings()
    assert google_play.rtdn_secret_valid("rtdn_test", settings)
    assert not google_play.rtdn_secret_valid("wrong", settings)
    assert not google_play.rtdn_secret_valid(None, settings)


async def test_google_product_purchase_grants_time(seeded_student) -> None:
    settings = _settings()
    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        product = await catalog.get_product_by_code(db, "hour_single")
        db.add(
            BillingPrice(
                product_id=product.id, provider="google_play", currency="USD",
                region="US", price_minor=299, provider_price_id="clasrum_hour_single",
                tax_inclusive=True, active=True,
            )
        )
        await db.flush()
        verification = google_play.PurchaseVerification(
            valid=True,
            product_id="clasrum_hour_single",
            kind="product",
            order_id="GPA.1234",
            purchase_token="token-1",
            purchase_state=0,
            acknowledgement_state=0,
        )
        result = await google_play.process_verified_purchase(
            db,
            student_id=seeded_student["id"],
            verification=verification,
            settings=settings,
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert result["ok"] is True
    assert result["granted"] is True
    assert summary.prepaid_seconds == 3600
    # hour_single has no validity window in catalog; prepaid balance is granted without forced expiry.
    assert summary.total_seconds == 3600


async def test_google_subscription_renewal_grants_once_per_order(seeded_student) -> None:
    settings = _settings()
    async with session_scope() as db:
        await catalog.ensure_catalog(db)
        product = await catalog.get_product_by_code(db, "student")
        db.add(
            BillingPrice(
                product_id=product.id, provider="google_play", currency="USD",
                region="US", price_minor=1999, provider_price_id="clasrum_student",
                tax_inclusive=True, active=True,
            )
        )
        await db.flush()
        expiry = utcnow() + timedelta(days=30)
        first = google_play.PurchaseVerification(
            valid=True, product_id="clasrum_student", kind="subscription",
            order_id="GPA.first", purchase_token="sub-token", expiry_time=expiry,
            auto_renewing=True,
        )
        await google_play.process_verified_purchase(
            db, student_id=seeded_student["id"], verification=first, settings=settings
        )
        second = google_play.PurchaseVerification(
            valid=True, product_id="clasrum_student", kind="subscription",
            order_id="GPA.first", purchase_token="sub-token", expiry_time=expiry,
            auto_renewing=True,
        )
        await google_play.process_verified_purchase(
            db, student_id=seeded_student["id"], verification=second, settings=settings
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    # student allowance (5 hours), granted exactly once for the same order.
    assert summary.subscription_seconds == 5 * 60 * 60


async def test_refund_puts_credits_on_hold(seeded_student) -> None:
    async with session_scope() as db:
        grant = await wallet.grant_seconds(
            db, seeded_student["id"], 600, source=wallet.SOURCE_TOPUP,
            idempotency_key="pay:refund", payment_id="pay_refund",
            expires_at=utcnow() + timedelta(days=90),
        )
        await wallet.mark_payment_lots(db, "pay_refund", status="disputed")
        expired = await wallet.expire_credits(
            db, student_id=seeded_student["id"], now=utcnow() + timedelta(days=100)
        )
        summary = await wallet.wallet_summary(db, seeded_student["id"])
    assert grant.credit_id is not None
    assert expired == 0
    assert summary.prepaid_seconds == 600
