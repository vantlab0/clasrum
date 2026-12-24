"""Tutoring-time billing REST surface + payment webhooks.

Customer routes (`/billing/*`) expose balances, the catalog, checkout and
payment history. Admin routes (`/billing/admin/*`) are gated by ADMIN_EMAILS.
Webhook routes (`/webhooks/*`) are the only paths that can grant time, and only
after provider signature/verification checks.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.billing import catalog, engine, payments, subscriptions, usage_report, wallet
from app.billing.providers import google_play, paddle
from app.config import get_settings
from app.core import errors
from app.core.deps import AdminUser, CurrentStudent, DbSession
from app.core.rate_limit import check_rate_limit
from app.db.billing_models import (
    BillingConfig,
    BillingLedgerEntry,
    BillingPayment,
    BillingPrice,
    BillingSession,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/billing", tags=["billing"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])

REGION_CURRENCY = {"US": "USD", "GB": "GBP", "EU": "EUR"}


def _currency_for(region: str, requested: str | None) -> str:
    if requested:
        return requested.upper()
    return REGION_CURRENCY.get((region or "").upper(), get_settings().billing_default_currency)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.isoformat()


def _product_payload(item: catalog.CatalogItem) -> dict[str, Any]:
    return {
        "code": item.code,
        "product_id": item.product_id,
        "kind": item.kind,
        "name": item.name,
        "description": item.description,
        "minutes": item.minutes,
        "allowance_seconds": item.allowance_seconds,
        "validity_days": item.validity_days,
        "price_minor": item.price_minor,
        "currency": item.currency,
        "region": item.region,
        "provider": item.provider,
        "provider_price_id": item.provider_price_id,
        "tax_inclusive": item.tax_inclusive,
        "active": item.active,
        "detail": item.detail,
    }


def _payment_payload(row: BillingPayment) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider": row.provider,
        "provider_payment_id": row.provider_payment_id,
        "kind": row.kind,
        "plan_code": row.plan_code,
        "product_id": row.product_id,
        "amount_minor": int(row.amount_minor or 0),
        "tax_minor": int(row.tax_minor or 0),
        "currency": row.currency,
        "status": row.status,
        "paid_at": _iso(row.paid_at),
        "refunded_at": _iso(row.refunded_at),
        "created_at": _iso(row.created_at),
    }


async def _overview(db, student_id: str, currency: str, region: str) -> dict[str, Any]:
    settings = get_settings()
    await wallet.expire_credits(db, student_id=student_id)
    summary = await wallet.wallet_summary(db, student_id)
    sub = await subscriptions.summary(db, student_id)
    packs = await catalog.list_catalog(db, currency=currency, region=region, kind="credit_pack")
    plans = await catalog.list_catalog(db, currency=currency, region=region, kind="subscription")
    topups = await catalog.list_catalog(db, currency=currency, region=region, kind="topup")
    history = await payments.history(db, student_id, limit=20)

    period_start = sub.current_period_start if sub else None
    consumed_stmt = select(func.coalesce(func.sum(-BillingLedgerEntry.amount_seconds), 0)).where(
        BillingLedgerEntry.student_id == student_id,
        BillingLedgerEntry.type == "debit",
    )
    if period_start is not None:
        consumed_stmt = consumed_stmt.where(BillingLedgerEntry.created_at >= period_start)
    consumed_seconds = int((await db.execute(consumed_stmt)).scalar_one() or 0)

    return {
        "wallet": {
            "subscription_seconds": summary.subscription_seconds,
            "prepaid_seconds": summary.prepaid_seconds,
            "total_seconds": summary.total_seconds,
            "total_minutes": summary.minutes,
            "next_expiration": _iso(summary.next_expiration),
            "legacy_usd_cents": summary.legacy_usd_cents,
            "legacy_ngn_kobo": summary.legacy_ngn_kobo,
            "active_session_id": summary.active_session_id,
        },
        "subscription": None
        if sub is None
        else {
            "plan_code": sub.plan_code,
            "status": sub.status,
            "provider": sub.provider,
            "entitled": sub.entitled,
            "allowance_seconds": sub.allowance_seconds,
            "current_period_start": _iso(sub.current_period_start),
            "current_period_end": _iso(sub.current_period_end),
            "cancel_at_period_end": sub.cancel_at_period_end,
            "price_minor": sub.price_minor,
            "currency": sub.currency,
        },
        "consumed_seconds": consumed_seconds,
        "consumed_minutes": consumed_seconds // 60,
        "products": {
            "credit_packs": [_product_payload(item) for item in packs],
            "subscriptions": [_product_payload(item) for item in plans],
            "topups": [_product_payload(item) for item in topups],
        },
        "history": [_payment_payload(row) for row in history],
        "providers": {
            "paddle": settings.paddle_configured,
            "google_play": settings.google_play_configured,
            "bachs": settings.bachs_configured,
        },
        "enforced": settings.billing_enforced,
        "currency": currency,
        "region": region,
        "server_time": _iso(datetime.now(timezone.utc)),
    }


@router.get("/overview")
async def billing_overview(
    student: CurrentStudent,
    db: DbSession,
    currency: str | None = Query(default=None, max_length=3),
    region: str | None = Query(default=None, max_length=8),
) -> dict[str, Any]:
    settings = get_settings()
    resolved_region = (region or settings.billing_default_region).upper()
    return await _overview(
        db, student.id, _currency_for(resolved_region, currency), resolved_region
    )


@router.get("/products")
async def billing_products(
    student: CurrentStudent,
    db: DbSession,
    kind: str | None = Query(default=None),
    currency: str | None = Query(default=None, max_length=3),
    region: str | None = Query(default=None, max_length=8),
    provider: str = Query(default="default", max_length=24),
) -> dict[str, Any]:
    settings = get_settings()
    resolved_region = (region or settings.billing_default_region).upper()
    items = await catalog.list_catalog(
        db,
        currency=_currency_for(resolved_region, currency),
        region=resolved_region,
        provider=provider,
        kind=kind,
    )
    return {
        "items": [_product_payload(item) for item in items],
        "currency": _currency_for(resolved_region, currency),
        "region": resolved_region,
    }


class CheckoutRequest(BaseModel):
    product_code: str = Field(min_length=1, max_length=64)
    provider: Literal["paddle", "google_play", "bachs"] | None = None
    currency: str | None = Field(default=None, max_length=3)
    region: str | None = Field(default=None, max_length=8)
    country: str | None = Field(default=None, max_length=2)


@router.post("/checkout")
async def billing_checkout(
    body: CheckoutRequest, student: CurrentStudent, db: DbSession
) -> dict[str, Any]:
    settings = get_settings()
    check_rate_limit("billing.checkout", student.id, max_calls=10)
    product = await catalog.get_product_by_code(db, body.product_code)
    if product is None or not product.active:
        raise errors.not_found("Tutoring package not found")
    region = (
        body.region
        or (catalog.region_for_country(body.country) if body.country else None)
        or settings.billing_default_region
    ).upper()
    currency = _currency_for(region, body.currency)
    provider = body.provider
    if provider is None:
        if settings.paddle_configured:
            provider = "paddle"
        elif settings.google_play_configured:
            provider = "google_play"
        elif settings.bachs_configured:
            provider = "bachs"
        else:
            raise errors.payments_unavailable(
                "No payment provider is configured for this deployment."
            )

    if provider == "paddle":
        try:
            return await paddle.create_checkout(
                db,
                student_id=student.id,
                student_email=student.email,
                product=product,
                currency=currency,
                region=region,
                settings=settings,
            )
        except paddle.PaddleError as exc:
            raise errors.payments_unavailable(str(exc)) from exc

    if provider == "google_play":
        if not settings.google_play_configured:
            raise errors.payments_unavailable("Google Play Billing is not configured.")
        price = await catalog.effective_price(
            db, product.id, currency=currency, region=region, provider="google_play"
        )
        if price is None or not price.provider_price_id:
            raise errors.payments_unavailable(
                "This package is not available on Google Play yet."
            )
        return {
            "provider": "google_play",
            "product_id": price.provider_price_id,
            "kind": product.kind,
            "plan_code": product.code,
            "allowance_seconds": int(product.allowance_seconds),
            "price_minor": int(price.price_minor),
            "currency": price.currency,
        }

    # Bachs checkout is USD-card recurring only in this integration.
    if product.kind != "subscription":
        raise errors.payments_unavailable(
            "Card checkout is available for monthly memberships. "
            "Choose another payment method for one-off tutoring time."
        )
    # Bachs currently bills USD cards only, so resolve the USD price for the plan.
    bachs_currency = "USD"
    bachs_price = await catalog.effective_price(
        db,
        product.id,
        currency=bachs_currency,
        region=catalog.REGION_US,
        provider="default",
    )
    if bachs_price is None:
        # Fall back to any active USD price for this product.
        items = await catalog.list_catalog(
            db, currency=bachs_currency, region=catalog.REGION_US, kind=product.kind
        )
        match = next((item for item in items if item.code == product.code), None)
        if match is None:
            raise errors.payments_unavailable(
                "This membership is not available for card checkout in USD yet."
            )
        amount_cents = int(match.price_minor)
    else:
        amount_cents = int(bachs_price.price_minor)
    try:
        result = await subscriptions.create_checkout(
            db,
            student,
            plan_code=product.code,
            amount_cents=amount_cents,
            currency=bachs_currency,
            settings=settings,
        )
    except errors.ApiError:
        raise
    return {"provider": "bachs", "currency": bachs_currency, **result}


class GooglePlayVerifyRequest(BaseModel):
    product_id: str = Field(min_length=1, max_length=160)
    purchase_token: str = Field(min_length=8, max_length=4096)
    subscription: bool = True


@router.post("/google-play/verify")
async def google_play_verify(
    body: GooglePlayVerifyRequest, student: CurrentStudent, db: DbSession
) -> dict[str, Any]:
    settings = get_settings()
    check_rate_limit("billing.google_verify", student.id, max_calls=15)
    if not settings.google_play_configured:
        raise errors.payments_unavailable("Google Play Billing is not configured.")
    try:
        if body.subscription:
            verification = await google_play.verify_subscription(
                settings, body.purchase_token
            )
        else:
            verification = await google_play.verify_product(
                settings, body.product_id, body.purchase_token
            )
    except google_play.GooglePlayError as exc:
        raise errors.payments_unavailable(str(exc)) from exc
    result = await google_play.process_verified_purchase(
        db,
        student_id=student.id,
        verification=verification,
        settings=settings,
    )
    if result.get("ok") and verification.acknowledgement_state == 0:
        # Best effort: Play requires acknowledgement within 3 days.
        try:
            if body.subscription:
                await google_play.acknowledge_subscription(
                    settings, body.product_id, body.purchase_token
                )
            else:
                await google_play.consume_product(
                    settings, body.product_id, body.purchase_token
                )
        except google_play.GooglePlayError:
            logger.warning("Google Play acknowledgement failed", exc_info=True)
    return result


@router.get("/history")
async def billing_history(
    student: CurrentStudent,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    rows = await payments.history(db, student.id, limit=limit)
    return {"items": [_payment_payload(row) for row in rows]}


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@router.get("/admin/usage-report")
async def admin_usage_report(
    admin: AdminUser,
    db: DbSession,
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
) -> dict[str, Any]:
    return await usage_report.build_usage_report(db, get_settings(), since=since, until=until)


@router.get("/admin/config")
async def admin_config(admin: AdminUser, db: DbSession) -> dict[str, Any]:
    rows = (await db.execute(select(BillingConfig).order_by(BillingConfig.key))).scalars().all()
    settings = get_settings()
    return {
        "items": [
            {"key": row.key, "value": row.value, "updated_by": row.updated_by}
            for row in rows
        ],
        "runtime": {
            "tick_seconds": settings.billing_tick_seconds,
            "warning_thresholds_seconds": settings.billing_warning_thresholds_seconds,
            "topup_expiry_days": settings.billing_topup_expiry_days,
            "min_start_seconds": settings.billing_min_start_seconds,
            "enforced": settings.billing_enforced,
        },
    }


class ConfigUpdate(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: Any


@router.put("/admin/config")
async def admin_update_config(
    body: ConfigUpdate, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    row = (
        await db.execute(select(BillingConfig).where(BillingConfig.key == body.key))
    ).scalar_one_or_none()
    before = {} if row is None else {"value": row.value}
    if row is None:
        row = BillingConfig(key=body.key, value=body.value, updated_by=admin.id)
        db.add(row)
    else:
        row.value = body.value
        row.updated_by = admin.id
    await db.flush()
    await wallet.audit(
        db, action="config.update", entity="billing_config", entity_id=body.key,
        actor_id=admin.id, before=before, after={"value": body.value},
    )
    return {"ok": True, "key": row.key, "value": row.value}


class PriceUpdate(BaseModel):
    provider: str = Field(default="default", max_length=24)
    currency: str = Field(min_length=3, max_length=3)
    region: str = Field(default="US", max_length=8)
    price_minor: int = Field(ge=0)
    provider_price_id: str | None = Field(default=None, max_length=128)
    tax_inclusive: bool = False
    active: bool = True


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    description: str | None = None
    allowance_seconds: int | None = Field(default=None, ge=0)
    validity_days: int | None = Field(default=None, ge=0)
    active: bool | None = None
    sort_order: int | None = None
    prices: list[PriceUpdate] | None = None


@router.patch("/admin/products/{code}")
async def admin_update_product(
    code: str, body: ProductUpdate, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    product = await catalog.get_product_by_code(db, code)
    if product is None:
        raise errors.not_found("Product not found")
    before = {
        "name": product.name,
        "description": product.description,
        "allowance_seconds": int(product.allowance_seconds),
        "validity_days": product.validity_days,
        "active": bool(product.active),
        "sort_order": int(product.sort_order),
    }
    if body.name is not None:
        product.name = body.name
    if body.description is not None:
        product.description = body.description
    if body.allowance_seconds is not None:
        product.allowance_seconds = body.allowance_seconds
    if body.validity_days is not None:
        product.validity_days = body.validity_days
    if body.active is not None:
        product.active = body.active
    if body.sort_order is not None:
        product.sort_order = body.sort_order
    for price in body.prices or []:
        row = (
            await db.execute(
                select(BillingPrice).where(
                    BillingPrice.product_id == product.id,
                    BillingPrice.provider == price.provider,
                    BillingPrice.currency == price.currency.upper(),
                    BillingPrice.region == price.region.upper(),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = BillingPrice(
                product_id=product.id,
                provider=price.provider,
                currency=price.currency.upper(),
                region=price.region.upper(),
                price_minor=price.price_minor,
                provider_price_id=price.provider_price_id,
                tax_inclusive=price.tax_inclusive,
                active=price.active,
            )
            db.add(row)
        else:
            row.price_minor = price.price_minor
            row.provider_price_id = price.provider_price_id
            row.tax_inclusive = price.tax_inclusive
            row.active = price.active
    await db.flush()
    await wallet.audit(
        db, action="product.update", entity="billing_product", entity_id=product.id,
        actor_id=admin.id, before=before,
        after={**before, "name": product.name, "active": bool(product.active)},
    )
    return {
        "ok": True,
        "product": {
            "code": product.code,
            "name": product.name,
            "allowance_seconds": int(product.allowance_seconds),
            "active": bool(product.active),
        },
    }


class AdjustmentRequest(BaseModel):
    student_id: str = Field(min_length=1, max_length=36)
    seconds: int = Field(ge=-864000, le=864000)
    reason: str = Field(min_length=3, max_length=300)


@router.post("/admin/adjust")
async def admin_adjust(
    body: AdjustmentRequest, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    check_rate_limit("billing.admin_adjust", admin.id, max_calls=30)
    if body.seconds >= 0:
        result = await wallet.grant_seconds(
            db,
            body.student_id,
            body.seconds,
            source=wallet.SOURCE_ADJUSTMENT,
            idempotency_key=f"admin:{admin.id}:{body.reason[:80]}:{body.seconds}",
            detail={"reason": body.reason, "admin_id": admin.id},
        )
    else:
        result = await wallet.debit_seconds(
            db,
            body.student_id,
            -body.seconds,
            idempotency_key=f"admin:{admin.id}:{body.reason[:80]}:{body.seconds}",
            detail={"reason": body.reason, "admin_id": admin.id},
        )
    await wallet.audit(
        db, action="wallet.adjust", entity="billing_wallet", entity_id=body.student_id,
        actor_id=admin.id, after={"seconds": body.seconds, "reason": body.reason},
    )
    return {
        "ok": True,
        "applied": result.applied,
        "seconds": body.seconds,
        "remaining_seconds": result.total_seconds
        if isinstance(result, wallet.GrantResult)
        else result.remaining_seconds,
    }


@router.post("/admin/reconcile/{student_id}")
async def admin_reconcile(
    student_id: str, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    report = await wallet.reconcile_wallet(db, student_id)
    await wallet.audit(
        db, action="wallet.reconcile", entity="billing_wallet", entity_id=student_id,
        actor_id=admin.id, after=report,
    )
    return {"ok": True, **report}


@router.get("/admin/sessions")
async def admin_sessions(admin: AdminUser, db: DbSession) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(BillingSession)
            .order_by(BillingSession.started_at.desc())
            .limit(100)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": row.id,
                "student_id": row.student_id,
                "lesson_id": row.lesson_id,
                "status": row.status,
                "seconds_billed": int(row.seconds_billed or 0),
                "started_at": _iso(row.started_at),
                "last_tick_at": _iso(row.last_tick_at),
                "ended_at": _iso(row.ended_at),
                "end_reason": row.end_reason,
                "cost_estimate_minor": int(row.cost_estimate_minor or 0),
                "cost_actual_minor": int(row.cost_actual_minor or 0),
            }
            for row in rows
        ]
    }


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------


@webhook_router.post("/paddle")
async def paddle_webhook(request: Request, db: DbSession) -> Response:
    settings = get_settings()
    if not settings.paddle_webhook_secret:
        return Response(status_code=503, content="Paddle webhook secret is not configured")
    raw = await request.body()
    header = request.headers.get("Paddle-Signature", "")
    if not paddle.verify_paddle_signature(raw, header, settings.paddle_webhook_secret):
        return Response(status_code=400, content="invalid signature")
    try:
        event = paddle.parse_paddle_event(raw)
        outcome = await paddle.process_paddle_event(db, event, settings)
    except paddle.PaddleError:
        return Response(status_code=400, content="invalid event")
    logger.info("Paddle webhook type=%s outcome=%s", event.get("event_type"), outcome)
    return Response(status_code=200, content="ok")


@webhook_router.post("/google-play")
async def google_play_webhook(
    request: Request,
    db: DbSession,
    secret: str | None = Query(default=None),
) -> Response:
    settings = get_settings()
    if not google_play.rtdn_secret_valid(secret, settings):
        return Response(status_code=401, content="invalid RTDN secret")
    body = await request.json()
    notification = google_play.decode_rtdn_message(body if isinstance(body, dict) else {})
    if notification is None:
        return Response(status_code=400, content="invalid RTDN payload")
    outcome = await google_play.handle_rtdn(db, notification, settings)
    logger.info("Google Play RTDN outcome=%s", outcome)
    return Response(status_code=200, content="ok")


__all__ = ["router", "webhook_router"]
