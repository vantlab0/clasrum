"""Google Play Billing verification and Real-Time Developer Notifications.

The backend is the authority: a purchase token reported by the Flutter client
is verified against the Android Publisher API before any time is granted, and
RTDN messages only trigger re-verification -- their payload is never trusted as
proof of payment.

Service-account authentication is implemented with a signed RS256 JWT
(``cryptography`` is already a dependency) exchanged for an OAuth2 access
token; no extra Google SDK is required.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import catalog, payments, subscriptions, wallet
from app.config import Settings
from app.db.base import utcnow
from app.db.billing_models import BillingProduct, BillingSubscription

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/androidpublisher"
PUBLISHER_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
OAUTH_TOKEN_URI = "https://oauth2.googleapis.com/token"

# subscriptionNotification.notificationType
RTDN_RECOVERED = 1
RTDN_RENEWED = 2
RTDN_CANCELED = 3
RTDN_PURCHASED = 4
RTDN_ON_HOLD = 5
RTDN_IN_GRACE = 6
RTDN_REVOKED = 7
RTDN_PRICE_CHANGE = 8
RTDN_PENDING = 12
RTDN_EXPIRED = 13


class GooglePlayError(Exception):
    """Verification/configuration failure (never carries credentials)."""


@dataclass
class PurchaseVerification:
    valid: bool
    product_id: str
    kind: str  # subscription | product
    order_id: str | None = None
    purchase_token: str = ""
    purchase_state: int = 0
    acknowledgement_state: int = 0
    expiry_time: datetime | None = None
    auto_renewing: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _service_account(settings: Settings) -> dict[str, Any]:
    raw = (settings.google_play_service_account_json or "").strip()
    if not raw:
        raise GooglePlayError("Google Play service account is not configured")
    try:
        if raw.startswith("{"):
            data = json.loads(raw)
        else:
            from pathlib import Path

            data = json.loads(Path(raw).read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise GooglePlayError("Google Play service account JSON is invalid") from exc
    if not data.get("client_email") or not data.get("private_key"):
        raise GooglePlayError("Google Play service account JSON is incomplete")
    return data


def build_assertion(service_account: dict[str, Any], *, now: int | None = None) -> str:
    """Signed JWT assertion for the OAuth2 service-account flow."""
    issued = int(time.time()) if now is None else int(now)
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": service_account["client_email"],
        "scope": SCOPE,
        "aud": service_account.get("token_uri") or OAUTH_TOKEN_URI,
        "iat": issued,
        "exp": issued + 3600,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    )
    private_key = serialization.load_pem_private_key(
        service_account["private_key"].encode(), password=None
    )
    signature = private_key.sign(
        signing_input.encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    return signing_input + "." + _b64url(signature)


async def get_access_token(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    account = _service_account(settings)
    assertion = build_assertion(account)
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    async with httpx.AsyncClient(timeout=20.0, **kwargs) as client:
        response = await client.post(
            account.get("token_uri") or OAUTH_TOKEN_URI,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
    if response.status_code >= 400:
        raise GooglePlayError(f"Google OAuth token exchange failed (HTTP {response.status_code})")
    token = (response.json() or {}).get("access_token")
    if not token:
        raise GooglePlayError("Google OAuth token exchange returned no access_token")
    return str(token)


def _parse_expiry(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def verify_subscription(
    settings: Settings,
    purchase_token: str,
    *,
    access_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> PurchaseVerification:
    package = settings.google_play_package_name
    token = access_token or await get_access_token(settings, transport=transport)
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    url = f"{PUBLISHER_BASE}/applications/{package}/purchases/subscriptionsv2/tokens/{purchase_token}"
    async with httpx.AsyncClient(timeout=20.0, **kwargs) as client:
        response = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    if response.status_code == 404:
        return PurchaseVerification(False, "", "subscription", purchase_token=purchase_token)
    if response.status_code >= 400:
        raise GooglePlayError(f"Google Play subscription lookup failed (HTTP {response.status_code})")
    data = response.json() or {}
    lines = data.get("lineItems") or []
    item = lines[0] if lines and isinstance(lines[0], dict) else {}
    product_id = str(item.get("productId") or "")
    expiry = _parse_expiry(item.get("expiryTime"))
    state = str(data.get("subscriptionState") or "")
    auto = bool((item.get("autoRenewingPlan") or {}).get("autoRenewEnabled"))
    valid = state in {"SUBSCRIPTION_STATE_ACTIVE", "SUBSCRIPTION_STATE_IN_GRACE_PERIOD"} and (
        expiry is None or expiry > utcnow()
    )
    return PurchaseVerification(
        valid=valid,
        product_id=product_id,
        kind="subscription",
        order_id=str(data.get("latestOrderId") or "") or None,
        purchase_token=purchase_token,
        purchase_state=0 if valid else 1,
        acknowledgement_state=1 if data.get("acknowledgementState") == "ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED" else 0,
        expiry_time=expiry,
        auto_renewing=auto,
        raw=data,
    )


async def verify_product(
    settings: Settings,
    product_id: str,
    purchase_token: str,
    *,
    access_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> PurchaseVerification:
    package = settings.google_play_package_name
    token = access_token or await get_access_token(settings, transport=transport)
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    url = (
        f"{PUBLISHER_BASE}/applications/{package}/purchases/products/"
        f"{product_id}/tokens/{purchase_token}"
    )
    async with httpx.AsyncClient(timeout=20.0, **kwargs) as client:
        response = await client.get(url, headers={"Authorization": f"Bearer {token}"})
    if response.status_code == 404:
        return PurchaseVerification(False, product_id, "product", purchase_token=purchase_token)
    if response.status_code >= 400:
        raise GooglePlayError(f"Google Play product lookup failed (HTTP {response.status_code})")
    data = response.json() or {}
    purchase_state = int(data.get("purchaseState") or 0)
    return PurchaseVerification(
        valid=purchase_state == 0,
        product_id=product_id,
        kind="product",
        order_id=str(data.get("orderId") or "") or None,
        purchase_token=purchase_token,
        purchase_state=purchase_state,
        acknowledgement_state=int(data.get("acknowledgementState") or 0),
        expiry_time=None,
        auto_renewing=False,
        raw=data,
    )


async def acknowledge_subscription(
    settings: Settings,
    product_id: str,
    purchase_token: str,
    *,
    access_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Acknowledge a subscription (required within 3 days by Play policy)."""
    package = settings.google_play_package_name
    token = access_token or await get_access_token(settings, transport=transport)
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    url = (
        f"{PUBLISHER_BASE}/applications/{package}/purchases/subscriptions/"
        f"{product_id}/tokens/{purchase_token}:acknowledge"
    )
    async with httpx.AsyncClient(timeout=20.0, **kwargs) as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {token}"}, json={})
    return response.status_code < 400


async def consume_product(
    settings: Settings,
    product_id: str,
    purchase_token: str,
    *,
    access_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    package = settings.google_play_package_name
    token = access_token or await get_access_token(settings, transport=transport)
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    url = (
        f"{PUBLISHER_BASE}/applications/{package}/purchases/products/"
        f"{product_id}/tokens/{purchase_token}:consume"
    )
    async with httpx.AsyncClient(timeout=20.0, **kwargs) as client:
        response = await client.post(url, headers={"Authorization": f"Bearer {token}"}, json={})
    return response.status_code < 400


# ---------------------------------------------------------------------------
# Fulfillment
# ---------------------------------------------------------------------------


async def _product_for_google(db: AsyncSession, product_id: str) -> BillingProduct | None:
    """Map a Play product id to a catalog product via billing_prices."""
    from app.db.billing_models import BillingPrice

    price = (
        await db.execute(
            select(BillingPrice).where(
                BillingPrice.provider == "google_play",
                BillingPrice.provider_price_id == product_id,
            )
        )
    ).scalar_one_or_none()
    if price is None:
        return await catalog.get_product_by_code(db, product_id)
    return await catalog.get_product(db, price.product_id)


async def process_verified_purchase(
    db: AsyncSession,
    *,
    student_id: str,
    verification: PurchaseVerification,
    settings: Settings,
) -> dict[str, Any]:
    """Persist a verified Play purchase and grant its tutoring time once."""
    if not verification.valid:
        return {"ok": False, "reason": "invalid_purchase"}
    product = await _product_for_google(db, verification.product_id)
    if product is None:
        return {"ok": False, "reason": "unknown_product"}

    payment = await payments.record_payment(
        db,
        provider=payments.PROVIDER_GOOGLE_PLAY,
        provider_payment_id=verification.order_id or verification.purchase_token,
        student_id=student_id,
        kind=product.kind,
        amount_minor=0,  # Google reports the charge in Play Console, not the API
        currency="USD",
        status=payments.PAYMENT_PAID,
        product_id=product.id,
        plan_code=product.code,
        provider_subscription_id=(
            verification.purchase_token if verification.kind == "subscription" else None
        ),
        detail={
            "purchase_token": verification.purchase_token,
            "acknowledgement_state": verification.acknowledgement_state,
            "order_id": verification.order_id,
        },
    )

    if verification.kind == "subscription":
        sub = await subscriptions.upsert_subscription(
            db,
            provider=payments.PROVIDER_GOOGLE_PLAY,
            provider_subscription_id=verification.purchase_token,
            student_id=student_id,
            plan_code=product.code,
            status=subscriptions.STATUS_ACTIVE,
            current_period_start=None,
            current_period_end=verification.expiry_time,
            cancel_at_period_end=not verification.auto_renewing,
            allowance_seconds=int(product.allowance_seconds),
            detail={"order_id": verification.order_id},
        )
        # Play renewals advance expiryTime; keying the lot on the order id
        # grants each paid renewal exactly once and expires unused time at the
        # paid-through date.
        grant = await wallet.grant_seconds(
            db,
            student_id,
            int(product.allowance_seconds),
            source=wallet.SOURCE_SUBSCRIPTION,
            idempotency_key=f"google:{verification.purchase_token}:{verification.order_id or verification.expiry_time}",
            expires_at=verification.expiry_time,
            payment_id=payment.id,
            subscription_id=sub.id,
            period_start=verification.expiry_time,
            period_end=verification.expiry_time,
            detail={"plan_code": product.code, "provider": "google_play"},
        )
        return {
            "ok": True,
            "kind": "subscription",
            "granted": grant.applied,
            "seconds": grant.seconds if grant.applied else 0,
            "expires_at": verification.expiry_time.isoformat() if verification.expiry_time else None,
        }

    grant = await wallet.grant_seconds(
        db,
        student_id,
        int(product.allowance_seconds),
        source=wallet.SOURCE_TOPUP if product.kind == "topup" else wallet.SOURCE_PREPAID,
        idempotency_key=f"google:{verification.purchase_token}:{verification.order_id}",
        expires_at=(
            utcnow()
            + timedelta(
                days=int(product.validity_days or settings.billing_topup_expiry_days)
            )
            if (product.validity_days or product.kind == "topup")
            else None
        ),
        payment_id=payment.id,
        detail={"plan_code": product.code, "provider": "google_play"},
    )
    return {
        "ok": True,
        "kind": product.kind,
        "granted": grant.applied,
        "seconds": grant.seconds if grant.applied else 0,
    }


# ---------------------------------------------------------------------------
# RTDN
# ---------------------------------------------------------------------------


def decode_rtdn_message(body: dict[str, Any]) -> dict[str, Any] | None:
    """Decode a Pub/Sub push body into the nested developer notification."""
    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    encoded = message.get("data")
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        raw = base64.b64decode(encoded).decode("utf-8")
        decoded = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


def rtdn_secret_valid(provided: str | None, settings: Settings) -> bool:
    expected = settings.google_play_rtdn_secret
    if not expected:
        return False
    return provided is not None and provided == expected


async def handle_rtdn(
    db: AsyncSession,
    notification: dict[str, Any],
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Re-verify a purchase token from an RTDN; never trust the payload."""
    if str(notification.get("packageName") or "") != settings.google_play_package_name:
        return "wrong_package"
    sub = notification.get("subscriptionNotification")
    if isinstance(sub, dict):
        token = str(sub.get("purchaseToken") or "")
        if not token:
            return "ignored"
        try:
            verification = await verify_subscription(settings, token, transport=transport)
        except GooglePlayError as exc:
            logger.warning("RTDN verification failed: %s", exc)
            return "verification_failed"
        if not verification.valid:
            row = await subscriptions.get_by_provider_id(
                db, payments.PROVIDER_GOOGLE_PLAY, token
            )
            if row is not None:
                await subscriptions.mark_status(
                    db, row, subscriptions.STATUS_EXPIRED
                )
            return "not_entitled"
        row = (
            await db.execute(
                select(BillingSubscription).where(
                    BillingSubscription.provider == payments.PROVIDER_GOOGLE_PLAY,
                    BillingSubscription.provider_subscription_id == token,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return "unmatched"
        result = await process_verified_purchase(
            db, student_id=row.student_id, verification=verification, settings=settings
        )
        return "renewed" if result.get("granted") else "no_grant"
    product = notification.get("oneTimeProductNotification")
    if isinstance(product, dict):
        logger.info("one-time RTDN received; verification happens on client report")
        return "one_time_notice"
    if notification.get("testNotification"):
        return "test"
    return "ignored"


__all__ = [
    "GooglePlayError",
    "PurchaseVerification",
    "acknowledge_subscription",
    "build_assertion",
    "consume_product",
    "decode_rtdn_message",
    "get_access_token",
    "handle_rtdn",
    "process_verified_purchase",
    "rtdn_secret_valid",
    "verify_product",
    "verify_subscription",
]
