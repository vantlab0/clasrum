"""Provider-independent payment records and tutoring-time fulfillment.

Only **verified provider webhooks** (or a verified Google Play purchase token)
may call :func:`fulfill_payment`. A frontend success redirect never grants
anything. Every fulfillment is idempotent by payment id, so duplicate webhook
deliveries converge.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import catalog, subscriptions, wallet
from app.config import Settings, get_settings
from app.db.base import utcnow
from app.db.billing_models import BillingPayment, BillingProduct, BillingSubscription

logger = logging.getLogger(__name__)

PAYMENT_PENDING = "pending"
PAYMENT_PAID = "paid"
PAYMENT_FAILED = "failed"
PAYMENT_REFUNDED = "refunded"
PAYMENT_DISPUTED = "disputed"
PAYMENT_CANCELED = "canceled"

PROVIDER_PADDLE = "paddle"
PROVIDER_GOOGLE_PLAY = "google_play"
PROVIDER_BACHS = "bachs"
PROVIDER_PAYSTACK = "paystack"


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _add_months(dt: datetime, months: int) -> datetime:
    month = dt.month - 1 + months
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def _add_years(dt: datetime, years: int) -> datetime:
    try:
        return dt.replace(year=dt.year + years)
    except ValueError:
        # Feb 29 -> Feb 28
        return dt.replace(month=2, day=28, year=dt.year + years)


@dataclass
class Fulfillment:
    applied: bool
    payment_id: str
    kind: str
    seconds: int = 0
    credit_id: str | None = None
    subscription_id: str | None = None
    reason: str = "ok"


async def record_payment(
    db: AsyncSession,
    *,
    provider: str,
    provider_payment_id: str,
    student_id: str | None,
    kind: str,
    amount_minor: int,
    currency: str,
    status: str,
    tax_minor: int = 0,
    product_id: str | None = None,
    plan_code: str | None = None,
    provider_subscription_id: str | None = None,
    checkout_reference: str | None = None,
    paid_at: datetime | None = None,
    detail: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> BillingPayment:
    """Create/update one payment from a verified provider event."""
    row = (
        await db.execute(
            select(BillingPayment).where(
                BillingPayment.provider == provider,
                BillingPayment.provider_payment_id == provider_payment_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = BillingPayment(
            provider=provider,
            provider_payment_id=provider_payment_id,
            student_id=student_id,
            product_id=product_id,
            plan_code=plan_code,
            kind=kind,
            amount_minor=max(0, int(amount_minor)),
            tax_minor=max(0, int(tax_minor)),
            currency=(currency or "USD").upper(),
            status=status.lower(),
            provider_subscription_id=provider_subscription_id,
            checkout_reference=checkout_reference,
            idempotency_key=idempotency_key or f"{provider}:{provider_payment_id}",
            detail=detail or {},
        )
        db.add(row)
    else:
        # Provider events are authoritative for money fields.
        row.amount_minor = max(0, int(amount_minor))
        row.tax_minor = max(0, int(tax_minor))
        row.currency = (currency or row.currency or "USD").upper()
        row.status = status.lower()
        if student_id:
            row.student_id = student_id
        if product_id:
            row.product_id = product_id
        if plan_code:
            row.plan_code = plan_code
        if provider_subscription_id:
            row.provider_subscription_id = provider_subscription_id
        row.detail = {**(row.detail or {}), **(detail or {})}
    if paid_at is not None:
        row.paid_at = _as_aware(paid_at)
    elif row.status == PAYMENT_PAID and row.paid_at is None:
        row.paid_at = utcnow()
    await db.flush()
    return row


async def get_payment(db: AsyncSession, payment_id: str) -> BillingPayment | None:
    return await db.get(BillingPayment, payment_id)


async def history(db: AsyncSession, student_id: str, limit: int = 50) -> list[BillingPayment]:
    return list(
        (
            await db.execute(
                select(BillingPayment)
                .where(BillingPayment.student_id == student_id)
                .order_by(BillingPayment.created_at.desc())
                .limit(max(1, min(limit, 200)))
            )
        ).scalars().all()
    )


async def _resolve_product(
    db: AsyncSession,
    payment: BillingPayment,
) -> BillingProduct | None:
    if payment.product_id:
        product = await catalog.get_product(db, payment.product_id)
        if product is not None:
            return product
    if payment.plan_code:
        return await catalog.get_product_by_code(db, payment.plan_code)
    return None


async def fulfill_payment(
    db: AsyncSession,
    payment: BillingPayment,
    *,
    settings: Settings | None = None,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
) -> Fulfillment:
    """Grant the purchased time. Call only for a verified paid payment."""
    settings = settings or get_settings()
    if payment.status != PAYMENT_PAID:
        return Fulfillment(False, payment.id, payment.kind, reason="not_paid")
    product = await _resolve_product(db, payment)
    if product is None:
        # Dynamic wallet top-up (no catalog product row): trusted server-side
        # allowance is stored on the payment record detail at initialization.
        if payment.kind == "topup" and payment.student_id:
            seconds = int((payment.detail or {}).get("allowance_seconds") or 0)
            if seconds <= 0:
                logger.warning("paid topup without allowance_seconds id=%s", payment.id)
                return Fulfillment(False, payment.id, payment.kind, reason="unknown_product")
            expires_at = None
            validity_days = (payment.detail or {}).get("validity_days")
            if validity_days is None:
                validity_days = int(settings.billing_topup_expiry_days)
            if validity_days is not None and int(validity_days) > 0:
                expires_at = utcnow() + timedelta(days=int(validity_days))
            grant = await wallet.grant_seconds(
                db,
                payment.student_id,
                seconds,
                source=wallet.SOURCE_TOPUP,
                idempotency_key=f"payment:{payment.id}",
                expires_at=expires_at,
                payment_id=payment.id,
                detail={"provider": payment.provider, "dynamic_topup": True},
            )
            payment.detail = {**(payment.detail or {}), "fulfilled_at": utcnow().isoformat()}
            await db.flush()
            return Fulfillment(
                grant.applied,
                payment.id,
                payment.kind,
                seconds=grant.seconds if grant.applied else 0,
                credit_id=grant.credit_id,
                reason="ok" if grant.applied else "already_fulfilled",
            )
        logger.warning("paid payment without a catalog product id=%s", payment.id)
        return Fulfillment(False, payment.id, payment.kind, reason="unknown_product")

    if product.kind == "subscription":
        now = utcnow()
        p_start = _as_aware(period_start) or now
        p_end = _as_aware(period_end)
        if p_end is None:
            interval = getattr(product, "billing_interval", None) or "month"
            if interval == "year":
                p_end = _add_years(p_start, 1)
            else:
                p_end = _add_months(p_start, 1)
        sub = await subscriptions.upsert_subscription(
            db,
            provider=payment.provider,
            provider_subscription_id=(
                payment.provider_subscription_id or payment.provider_payment_id
            ),
            student_id=payment.student_id or "",
            plan_code=product.code,
            status=subscriptions.STATUS_ACTIVE,
            current_period_start=p_start,
            current_period_end=p_end,
            price_minor=int(payment.amount_minor),
            currency=payment.currency,
            allowance_seconds=int(product.allowance_seconds),
            detail={"payment_id": payment.id},
        )
        grant = await subscriptions.grant_period_allowance(
            db, sub, period_start=p_start, period_end=p_end
        )
        payment.detail = {**(payment.detail or {}), "fulfilled_at": utcnow().isoformat()}
        await db.flush()
        return Fulfillment(
            grant.applied,
            payment.id,
            product.kind,
            seconds=grant.seconds if grant.applied else 0,
            credit_id=grant.credit_id,
            subscription_id=sub.id,
            reason="ok" if grant.applied else "already_fulfilled",
        )

    # One-off credit pack / top-up.
    expires_at = None
    validity_days = product.validity_days
    if validity_days is None and product.kind == "topup":
        validity_days = int(settings.billing_topup_expiry_days)
    if validity_days is not None and int(validity_days) > 0:
        expires_at = utcnow() + timedelta(days=int(validity_days))
    grant = await wallet.grant_seconds(
        db,
        payment.student_id or "",
        int(product.allowance_seconds),
        source=wallet.SOURCE_TOPUP if product.kind == "topup" else wallet.SOURCE_PREPAID,
        idempotency_key=f"payment:{payment.id}",
        expires_at=expires_at,
        payment_id=payment.id,
        detail={"product_code": product.code, "provider": payment.provider},
    )
    payment.detail = {**(payment.detail or {}), "fulfilled_at": utcnow().isoformat()}
    await db.flush()
    return Fulfillment(
        grant.applied,
        payment.id,
        product.kind,
        seconds=grant.seconds if grant.applied else 0,
        credit_id=grant.credit_id,
        reason="ok" if grant.applied else "already_fulfilled",
    )


async def apply_payment_status(
    db: AsyncSession,
    payment: BillingPayment,
    status: str,
    *,
    detail: dict[str, Any] | None = None,
) -> BillingPayment:
    """Refund / chargeback / failure reconciliation.

    Refunds and disputes put the granted lots on hold (never silently expired)
    and suspend the related membership until the provider resolves it.
    """
    status = status.lower()
    payment.status = status
    payment.detail = {**(payment.detail or {}), **(detail or {})}
    if status in {PAYMENT_REFUNDED, PAYMENT_DISPUTED}:
        payment.refunded_at = utcnow()
        await wallet.mark_payment_lots(
            db,
            payment.id,
            status=status,
            hold_expiration=True,
        )
        if payment.provider_subscription_id:
            sub = await subscriptions.get_by_provider_id(
                db, payment.provider, payment.provider_subscription_id
            )
            if sub is not None:
                await subscriptions.mark_status(
                    db,
                    sub,
                    subscriptions.STATUS_PAUSED
                    if status == PAYMENT_DISPUTED
                    else subscriptions.STATUS_CANCELED,
                )
    elif status == PAYMENT_FAILED:
        if payment.provider_subscription_id:
            sub = await subscriptions.get_by_provider_id(
                db, payment.provider, payment.provider_subscription_id
            )
            if sub is not None:
                await subscriptions.mark_status(db, sub, subscriptions.STATUS_PAST_DUE)
    await db.flush()
    return payment


__all__ = [
    "Fulfillment",
    "PAYMENT_CANCELED",
    "PAYMENT_DISPUTED",
    "PAYMENT_FAILED",
    "PAYMENT_PAID",
    "PAYMENT_PENDING",
    "PAYMENT_REFUNDED",
    "PROVIDER_BACHS",
    "PROVIDER_GOOGLE_PLAY",
    "PROVIDER_PADDLE",
    "apply_payment_status",
    "fulfill_payment",
    "get_payment",
    "history",
    "record_payment",
]
