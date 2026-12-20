"""Paddle Billing integration: webhook verification, reconciliation, checkout.

Paddle sends ``Paddle-Signature: ts=<unix>;h1=<hex>`` where the hex is
HMAC-SHA256 over ``"<ts>:<raw body>"`` with the notification secret. Signature
verification happens on the raw body before parsing, with a replay window.

Only verified events grant time. ``transaction.completed`` is the payment
truth; subscription events update status/period but never grant an allowance on
their own, so a failed payment cannot create credits.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import catalog, payments, subscriptions
from app.config import Settings
from app.db.base import utcnow
from app.db.billing_models import (
    BillingPayment,
    BillingPrice,
    BillingProduct,
    BillingWebhookEvent,
)

logger = logging.getLogger(__name__)

DEFAULT_TOLERANCE_SECONDS = 300
SANDBOX_API = "https://sandbox-api.paddle.com"
PRODUCTION_API = "https://api.paddle.com"


class PaddleError(Exception):
    """Recoverable Paddle integration failure (never carries secrets)."""


def verify_paddle_signature(
    raw_body: bytes,
    signature_header: str,
    secret: str,
    *,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
    now: int | None = None,
) -> bool:
    """Verify ``Paddle-Signature`` against the raw request body."""
    if not secret or not signature_header:
        return False
    timestamp: int | None = None
    hashes: list[str] = []
    for part in signature_header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == "ts":
            try:
                timestamp = int(value)
            except ValueError:
                return False
        elif key == "h1":
            hashes.append(value.strip())
    if timestamp is None or not hashes:
        return False
    current = int(time.time()) if now is None else int(now)
    if abs(current - timestamp) > tolerance:
        return False
    message = f"{timestamp}.".encode() + raw_body
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, candidate) for candidate in hashes)


def parse_paddle_event(raw_body: bytes) -> dict[str, Any]:
    event = json.loads(raw_body.decode("utf-8"))
    if not isinstance(event, dict):
        raise PaddleError("Paddle event must be a JSON object")
    return event


def _as_aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def _price_product(
    db: AsyncSession, provider_price_id: str | None
) -> tuple[BillingProduct | None, BillingPrice | None]:
    if not provider_price_id:
        return None, None
    price = (
        await db.execute(
            select(BillingPrice).where(
                BillingPrice.provider == "paddle",
                BillingPrice.provider_price_id == provider_price_id,
            )
        )
    ).scalar_one_or_none()
    if price is None:
        return None, None
    return await catalog.get_product(db, price.product_id), price


def _totals(data: dict[str, Any]) -> tuple[int, int, str]:
    details = data.get("details") if isinstance(data.get("details"), dict) else {}
    totals = details.get("totals") if isinstance(details.get("totals"), dict) else {}
    total = int(totals.get("total") or 0)
    tax = int(totals.get("tax") or 0)
    currency = str(data.get("currency_code") or "USD").upper()
    return total, tax, currency


def _subscription_period(data: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    period = data.get("current_billing_period")
    if not isinstance(period, dict):
        return None, None
    return _as_aware(period.get("starts_at")), _as_aware(period.get("ends_at"))


async def _record_event(
    db: AsyncSession, event: dict[str, Any]
) -> tuple[BillingWebhookEvent | None, bool]:
    event_id = str(event.get("event_id") or event.get("notification_id") or "")
    if not event_id:
        return None, False
    existing = (
        await db.execute(
            select(BillingWebhookEvent).where(
                BillingWebhookEvent.provider == "paddle",
                BillingWebhookEvent.event_id == event_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None and existing.processed:
        return existing, True
    if existing is None:
        existing = BillingWebhookEvent(
            provider="paddle",
            event_id=event_id,
            event_type=str(event.get("event_type") or ""),
            processed=False,
            payload=event,
        )
        db.add(existing)
        await db.flush()
    return existing, False


async def process_paddle_event(
    db: AsyncSession, event: dict[str, Any], settings: Settings
) -> str:
    """Apply one *verified* Paddle event. Safe to replay."""
    record, duplicate = await _record_event(db, event)
    if duplicate:
        return "duplicate"
    event_type = str(event.get("event_type") or "")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    outcome = "ignored"
    try:
        if event_type == "transaction.completed":
            outcome = await _on_transaction_completed(db, data, settings)
        elif event_type in {"subscription.created", "subscription.updated"}:
            outcome = await _on_subscription_changed(db, data)
        elif event_type == "subscription.canceled":
            outcome = await _on_subscription_canceled(db, data)
        elif event_type in {"adjustment.created", "adjustment.updated"}:
            outcome = await _on_adjustment(db, data)
        if record is not None:
            record.processed = True
    except Exception as exc:  # noqa: BLE001 - record and let Paddle retry
        if record is not None:
            record.error = f"{type(exc).__name__}: {str(exc)[:300]}"
        logger.warning("Paddle event failed type=%s: %s", event_type, exc, exc_info=True)
        raise
    return outcome


async def _on_transaction_completed(
    db: AsyncSession, data: dict[str, Any], settings: Settings
) -> str:
    status = str(data.get("status") or "").lower()
    if status not in {"completed", "paid", "billed"}:
        return f"transaction_{status or 'unknown'}"
    custom = data.get("custom_data") if isinstance(data.get("custom_data"), dict) else {}
    student_id = str(custom.get("student_id") or "") or None
    subscription_id = str(data.get("subscription_id") or "") or None
    origin = str(data.get("origin") or "")
    items = (
        (data.get("items") or [])
        if isinstance(data.get("items"), list)
        else ((data.get("details") or {}).get("line_items") or [])
    )
    price_id = None
    for item in items:
        if not isinstance(item, dict):
            continue
        price = item.get("price") if isinstance(item.get("price"), dict) else {}
        price_id = str(item.get("price_id") or price.get("id") or "") or None
        if price_id:
            break
    product, price = await _price_product(db, price_id)
    if product is None:
        logger.warning("Paddle transaction %s has unmapped price %s", data.get("id"), price_id)
        return "unmapped_price"
    total, tax, currency = _totals(data)
    billing_period = data.get("billing_period") if isinstance(data.get("billing_period"), dict) else {}
    period_start = _as_aware(billing_period.get("starts_at"))
    period_end = _as_aware(billing_period.get("ends_at"))
    if period_start is None and subscription_id:
        # The transaction may not carry the period; the subscription mirror does.
        sub_row = await subscriptions.get_by_provider_id(
            db, payments.PROVIDER_PADDLE, subscription_id
        )
        if sub_row is not None:
            period_start = sub_row.current_period_start
            period_end = sub_row.current_period_end
    payment = await payments.record_payment(
        db,
        provider=payments.PROVIDER_PADDLE,
        provider_payment_id=str(data.get("id") or ""),
        student_id=student_id,
        kind=product.kind,
        amount_minor=total,
        tax_minor=tax,
        currency=currency,
        status=payments.PAYMENT_PAID,
        product_id=product.id,
        plan_code=product.code,
        provider_subscription_id=subscription_id,
        detail={"origin": origin, "price_id": price_id},
    )
    if student_id is None:
        return "unmatched_student"
    return (await payments.fulfill_payment(
        db, payment, settings=settings, period_start=period_start, period_end=period_end
    )).reason


async def _on_subscription_changed(db: AsyncSession, data: dict[str, Any]) -> str:
    sub_id = str(data.get("id") or "")
    if not sub_id:
        return "ignored"
    custom = data.get("custom_data") if isinstance(data.get("custom_data"), dict) else {}
    student_id = str(custom.get("student_id") or "")
    items = data.get("items") if isinstance(data.get("items"), list) else []
    price_id = None
    if items and isinstance(items[0], dict):
        price = items[0].get("price") if isinstance(items[0].get("price"), dict) else {}
        price_id = str(items[0].get("price_id") or price.get("id") or "") or None
    product, price = await _price_product(db, price_id)
    if not student_id or product is None:
        return "unmatched"
    start, end = _subscription_period(data)
    status = str(data.get("status") or "active")
    mapped = {
        "active": subscriptions.STATUS_ACTIVE,
        "trialing": subscriptions.STATUS_TRIALING,
        "past_due": subscriptions.STATUS_PAST_DUE,
        "paused": subscriptions.STATUS_PAUSED,
        "canceled": subscriptions.STATUS_CANCELED,
    }.get(status.lower(), subscriptions.STATUS_INCOMPLETE)
    await subscriptions.upsert_subscription(
        db,
        provider=payments.PROVIDER_PADDLE,
        provider_subscription_id=sub_id,
        student_id=student_id,
        plan_code=product.code,
        status=mapped,
        current_period_start=start,
        current_period_end=end,
        cancel_at_period_end=bool(data.get("scheduled_change")),
        price_minor=int((price.price_minor if price else 0)),
        currency=(price.currency if price else "USD"),
        allowance_seconds=int(product.allowance_seconds),
        detail={"paddle_status": status},
    )
    return f"subscription_{mapped}"


async def _on_subscription_canceled(db: AsyncSession, data: dict[str, Any]) -> str:
    sub_id = str(data.get("id") or "")
    sub = await subscriptions.get_by_provider_id(db, payments.PROVIDER_PADDLE, sub_id)
    if sub is None:
        return "unmatched"
    await subscriptions.mark_status(db, sub, subscriptions.STATUS_CANCELED)
    return "subscription_canceled"


async def _on_adjustment(db: AsyncSession, data: dict[str, Any]) -> str:
    status = str(data.get("status") or "").lower()
    action = str(data.get("action") or "").lower()
    if status not in {"approved", "completed"}:
        return f"adjustment_{status or 'pending'}"
    transaction_id = str(data.get("transaction_id") or "")
    if not transaction_id:
        return "ignored"
    payment = (
        await db.execute(
            select(BillingPayment).where(
                BillingPayment.provider == payments.PROVIDER_PADDLE,
                BillingPayment.provider_payment_id == transaction_id,
            )
        )
    ).scalar_one_or_none()
    if payment is None:
        return "unmatched"
    target = payments.PAYMENT_DISPUTED if "chargeback" in action else payments.PAYMENT_REFUNDED
    await payments.apply_payment_status(
        db, payment, target, detail={"paddle_adjustment_id": data.get("id"), "action": action}
    )
    return target


# ---------------------------------------------------------------------------
# Checkout (requires PADDLE_API_KEY; price ids come from the DB)
# ---------------------------------------------------------------------------


async def create_checkout(
    db: AsyncSession,
    *,
    student_id: str,
    student_email: str,
    product: BillingProduct,
    currency: str,
    region: str,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if not settings.paddle_api_key.strip():
        raise PaddleError("Paddle is not configured (PADDLE_API_KEY)")
    price = await catalog.effective_price(
        db, product.id, currency=currency, region=region, provider="paddle"
    )
    if price is None or not price.provider_price_id:
        raise PaddleError(
            "No Paddle price id is configured for this product/currency; "
            "add it in the billing admin configuration"
        )
    base = SANDBOX_API if settings.paddle_environment != "production" else PRODUCTION_API
    payload = {
        "items": [{"price_id": price.provider_price_id, "quantity": 1}],
        "custom_data": {"student_id": student_id},
        "customer": {"email": student_email},
    }
    kwargs: dict[str, Any] = {}
    if transport is not None:
        kwargs["transport"] = transport
    async with httpx.AsyncClient(timeout=30.0, **kwargs) as client:
        response = await client.post(
            f"{base}/transactions",
            headers={
                "Authorization": f"Bearer {settings.paddle_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    if response.status_code >= 400:
        raise PaddleError(f"Paddle checkout failed (HTTP {response.status_code})")
    data = (response.json() or {}).get("data") or {}
    checkout = data.get("checkout") if isinstance(data.get("checkout"), dict) else {}
    return {
        "provider": "paddle",
        "checkout_id": data.get("id"),
        "checkout_url": checkout.get("url"),
        "transaction_id": data.get("id"),
        "currency": price.currency,
        "price_minor": int(price.price_minor),
    }


__all__ = [
    "PaddleError",
    "create_checkout",
    "parse_paddle_event",
    "process_paddle_event",
    "verify_paddle_signature",
]
