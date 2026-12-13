"""Wallet service: balances, top-ups, lesson debits and webhook crediting.

The wallet is an internal ledger mirroring money Bachs has settled to the
platform account. Top-ups are funded through Bachs bank-transfer checkout
(Option C); the ``collection.succeeded`` webhook is the only thing that
credits a wallet — never a client-side redirect.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.contracts import dtos
from app.core import errors
from app.db.models import (
    BachsWebhookEvent,
    User,
    Wallet,
    WalletTopup,
    WalletTransaction,
)
from app.payments.bachs_client import BachsClient, BachsError
from app.payments.money import (
    MAX_TOPUP_KOBO,
    MIN_TOPUP_KOBO,
    format_kobo,
    parse_ngn_to_kobo,
    price_per_minute_kobo,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# wallet reads / balance guards
# ---------------------------------------------------------------------------


async def ensure_wallet(db: AsyncSession, student_id: str) -> Wallet:
    wallet = (
        await db.execute(select(Wallet).where(Wallet.student_id == student_id))
    ).scalar_one_or_none()
    if wallet is None:
        wallet = Wallet(student_id=student_id, currency="NGN", balance_kobo=0)
        db.add(wallet)
        await db.flush()
    return wallet


async def require_lesson_balance(
    db: AsyncSession, student: User, price_kobo: int
) -> Wallet:
    """Raise 402 before any lesson work starts when the wallet cannot pay."""
    wallet = await ensure_wallet(db, student.id)
    if wallet.balance_kobo < price_kobo:
        raise errors.insufficient_funds(
            "Insufficient wallet balance for a live tutorial. "
            "Top up your wallet to continue.",
            details={
                "balance_ngn": format_kobo(wallet.balance_kobo),
                "lesson_price_ngn": format_kobo(price_kobo),
                "currency": "NGN",
            },
        )
    return wallet


# ---------------------------------------------------------------------------
# ledger movements (same DB transaction as the caller's work)
# ---------------------------------------------------------------------------


async def debit_for_lesson(
    db: AsyncSession, student: User, lesson_id: str, price_kobo: int
) -> WalletTransaction:
    """Atomically debit the flat lesson price; 402 when the balance is short.

    The conditional UPDATE is the race guard: two concurrent lesson
    creations cannot both spend the same kobo. The ledger ``reference`` is
    unique per lesson, so a retried debit for the same lesson is a no-op
    conflict rather than a double charge.
    """
    reference = f"lesson:{lesson_id}"
    existing = (
        await db.execute(
            select(WalletTransaction).where(WalletTransaction.reference == reference)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    await ensure_wallet(db, student.id)
    result = await db.execute(
        update(Wallet)
        .where(Wallet.student_id == student.id, Wallet.balance_kobo >= price_kobo)
        .values(balance_kobo=Wallet.balance_kobo - price_kobo)
    )
    if result.rowcount != 1:
        raise errors.insufficient_funds(
            "Insufficient wallet balance for a live tutorial. "
            "Top up your wallet to continue.",
            details={"lesson_price_ngn": format_kobo(price_kobo), "currency": "NGN"},
        )
    wallet = (
        await db.execute(select(Wallet).where(Wallet.student_id == student.id))
    ).scalar_one()
    txn = WalletTransaction(
        student_id=student.id,
        type="lesson_debit",
        amount_kobo=-price_kobo,
        balance_after_kobo=wallet.balance_kobo,
        reference=reference,
        lesson_id=lesson_id,
        detail={"currency": "NGN"},
    )
    db.add(txn)
    # A concurrent duplicate debit surfaces as an IntegrityError here; the
    # request transaction rolls back (500) and Bachs/client retry then hits
    # the `existing` fast-path above instead of double-charging.
    await db.flush()
    return txn


async def _credit_topup(
    db: AsyncSession,
    topup: WalletTopup,
    *,
    credited_kobo: int,
    fee_kobo: int | None,
    charge_id: str | None,
    checkout_id: str | None,
) -> WalletTransaction:
    wallet = await ensure_wallet(db, topup.student_id)
    result = await db.execute(
        update(Wallet)
        .where(Wallet.student_id == topup.student_id)
        .values(balance_kobo=Wallet.balance_kobo + credited_kobo)
    )
    if result.rowcount != 1:  # pragma: no cover - wallet ensured above
        raise errors.internal_error("Wallet credit failed")
    await db.refresh(wallet)
    txn = WalletTransaction(
        student_id=topup.student_id,
        type="topup_credit",
        amount_kobo=credited_kobo,
        balance_after_kobo=wallet.balance_kobo,
        reference=f"topup:{topup.id}",
        bachs_charge_id=charge_id,
        bachs_checkout_id=checkout_id,
        topup_id=topup.id,
        detail={
            "currency": "NGN",
            "gross_amount_ngn": format_kobo(topup.amount_kobo),
            "processing_fee_ngn": format_kobo(fee_kobo) if fee_kobo is not None else None,
        },
    )
    db.add(txn)
    topup.status = "credited"
    topup.credited_kobo = credited_kobo
    topup.processing_fee_kobo = fee_kobo
    topup.bachs_charge_id = charge_id
    topup.bachs_checkout_id = checkout_id or topup.bachs_checkout_id
    await db.flush()
    return txn


async def debit_for_lesson_minute(
    db: AsyncSession,
    student_id: str,
    lesson_id: str,
    minute_index: int,
    price_kobo: int,
) -> WalletTransaction | None:
    """Debit one prepaid live-tutorial minute. None when balance is short.

    ``minute_index`` is 1-based and unique per lesson (ledger reference
    ``lesson:<id>:minute:<n>``), so a retried tick can never double-charge
    the same minute. The conditional UPDATE makes the debit atomic: the
    balance can cover the minute or it cannot, with no partial spend.
    """
    reference = f"lesson:{lesson_id}:minute:{minute_index}"
    existing = (
        await db.execute(
            select(WalletTransaction).where(WalletTransaction.reference == reference)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    await ensure_wallet(db, student_id)
    result = await db.execute(
        update(Wallet)
        .where(Wallet.student_id == student_id, Wallet.balance_kobo >= price_kobo)
        .values(balance_kobo=Wallet.balance_kobo - price_kobo)
    )
    if result.rowcount != 1:
        return None
    wallet = (
        await db.execute(select(Wallet).where(Wallet.student_id == student_id))
    ).scalar_one()
    txn = WalletTransaction(
        student_id=student_id,
        type="lesson_minute_debit",
        amount_kobo=-price_kobo,
        balance_after_kobo=wallet.balance_kobo,
        reference=reference,
        lesson_id=lesson_id,
        detail={"currency": "NGN", "minute_index": minute_index},
    )
    db.add(txn)
    await db.flush()
    return txn


# ---------------------------------------------------------------------------
# top-ups via Bachs bank-transfer checkout
# ---------------------------------------------------------------------------


def _parse_stored_expiry(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def create_topup(
    db: AsyncSession,
    student: User,
    amount_kobo: int,
    *,
    settings: Settings | None = None,
    client: BachsClient | None = None,
) -> WalletTopup:
    settings = settings or get_settings()
    if amount_kobo < MIN_TOPUP_KOBO or amount_kobo > MAX_TOPUP_KOBO:
        raise errors.invalid_arguments(
            f"Top-up amount must be between {format_kobo(MIN_TOPUP_KOBO)} and "
            f"{format_kobo(MAX_TOPUP_KOBO)} NGN"
        )
    await ensure_wallet(db, student.id)
    reference = f"clasrum-topup-{uuid.uuid4().hex}"
    topup = WalletTopup(
        student_id=student.id,
        reference=reference,
        currency="NGN",
        amount_kobo=amount_kobo,
        status="pending",
    )
    db.add(topup)
    await db.flush()

    bach = client or BachsClient(settings)
    try:
        checkout = await bach.create_bank_transfer_checkout(
            amount_kobo=amount_kobo,
            reference=reference,
            customer_email=student.email,
            customer_name=student.display_name,
            success_url=settings.bachs_checkout_success_url.strip() or None,
            cancel_url=settings.bachs_checkout_cancel_url.strip() or None,
            idempotency_key=reference,
        )
    except BachsError as exc:
        topup.status = "failed"
        await db.flush()
        logger.warning("wallet top-up checkout failed for student %s: %s", student.id, exc)
        raise errors.payments_unavailable(
            "Could not start the bank-transfer checkout. Please try again.",
            details={"retryable": True},
        ) from exc

    topup.bachs_checkout_id = checkout.get("checkout_id")
    topup.checkout_url = checkout.get("checkout_url")
    topup.expires_at = _parse_stored_expiry(checkout.get("expires_at"))
    await db.flush()
    return topup


async def get_topup_for_student(
    db: AsyncSession, student: User, topup_id: str
) -> WalletTopup:
    topup = await db.get(WalletTopup, topup_id)
    if topup is None:
        raise errors.not_found("Top-up not found")
    if topup.student_id != student.id:
        raise errors.forbidden("Top-up belongs to another student")
    return topup


async def list_transactions(
    db: AsyncSession, student: User, *, limit: int = 50, offset: int = 0
) -> tuple[list[WalletTransaction], int]:
    from sqlalchemy import func

    total = (
        await db.execute(
            select(func.count())
            .select_from(WalletTransaction)
            .where(WalletTransaction.student_id == student.id)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(WalletTransaction)
            .where(WalletTransaction.student_id == student.id)
            .order_by(WalletTransaction.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    return list(rows), int(total)


# ---------------------------------------------------------------------------
# Bachs webhook processing (signature already verified by the router)
# ---------------------------------------------------------------------------


async def process_bachs_event(db: AsyncSession, event: dict[str, Any]) -> str:
    """Apply one verified Bachs event. Returns a short outcome string.

    Safe to replay: deliveries are deduplicated on the event ``id`` and a
    top-up is credited at most once (unique ledger reference/charge id).
    Money only moves on ``collection.succeeded`` for a known checkout
    reference — ``checkout.completed`` alone never credits.
    """
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}

    if not event_id:
        logger.warning("Bachs event without id ignored type=%s", event_type)
        return "ignored"

    existing = (
        await db.execute(
            select(BachsWebhookEvent).where(BachsWebhookEvent.event_id == event_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return "duplicate"

    record = BachsWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        bachs_charge_id=data.get("charge_id"),
        bachs_checkout_id=data.get("checkout_id"),
        reference=data.get("reference"),
        processed=False,
        payload=event,
    )
    db.add(record)
    await db.flush()

    outcome = "ignored"
    if event_type == "collection.succeeded":
        outcome = await _apply_collection_succeeded(db, data)
    elif event_type == "checkout.completed":
        outcome = "checkout_completed"
    record.processed = True
    await db.flush()
    return outcome


async def _apply_collection_succeeded(db: AsyncSession, data: dict[str, Any]) -> str:
    checkout_id = data.get("checkout_id")
    if not checkout_id:
        # A permanent virtual-account deposit, not a wallet checkout.
        return "ignored"
    reference = data.get("reference")
    if not reference:
        logger.warning("collection.succeeded without reference charge=%s", data.get("charge_id"))
        return "unmatched"

    topup = (
        await db.execute(
            select(WalletTopup).where(WalletTopup.reference == str(reference))
        )
    ).scalar_one_or_none()
    if topup is None:
        logger.warning("collection.succeeded for unknown wallet reference")
        return "unmatched"

    status = str(data.get("status") or "").upper()
    if status not in {"SUCCEEDED", "ACCEPTED", "OVERPAID"}:
        return "ignored"

    currency = str(data.get("settlement_currency") or data.get("currency") or "NGN").upper()
    if currency != "NGN":
        logger.warning("collection.succeeded in unsupported currency %s", currency)
        return "unmatched"

    settled_raw = data.get("settlement_amount")
    if settled_raw is None:
        settled_raw = data.get("amount")
    try:
        credited_kobo = parse_ngn_to_kobo(settled_raw)
    except (TypeError, ValueError):
        logger.warning("collection.succeeded with unparseable settlement amount")
        return "unmatched"
    if credited_kobo <= 0:
        return "unmatched"

    fee_kobo: int | None = None
    if data.get("processing_fee") is not None:
        try:
            fee_kobo = parse_ngn_to_kobo(data["processing_fee"])
        except (TypeError, ValueError):
            fee_kobo = None

    if topup.status == "credited":
        return "already_credited"
    charge_id = str(data["charge_id"]) if data.get("charge_id") else None
    if charge_id:
        existing_txn = (
            await db.execute(
                select(WalletTransaction).where(
                    WalletTransaction.bachs_charge_id == charge_id
                )
            )
        ).scalar_one_or_none()
        if existing_txn is not None:
            return "already_credited"

    await _credit_topup(
        db,
        topup,
        credited_kobo=credited_kobo,
        fee_kobo=fee_kobo,
        charge_id=charge_id,
        checkout_id=str(checkout_id),
    )
    return "credited"


# ---------------------------------------------------------------------------
# DTO builders
# ---------------------------------------------------------------------------


def overview_dto(db_wallet: Wallet, settings: Settings) -> dtos.WalletOverview:
    per_minute = format_kobo(price_per_minute_kobo(settings))
    return dtos.WalletOverview(
        balance_ngn=format_kobo(db_wallet.balance_kobo),
        balance_kobo=db_wallet.balance_kobo,
        currency="NGN",
        price_per_minute_ngn=per_minute,
        lesson_price_ngn=per_minute,
        payments_enabled=settings.payments_ready,
        configured=settings.bachs_configured,
    )


def topup_dto(topup: WalletTopup) -> dtos.WalletTopupResponse:
    return dtos.WalletTopupResponse(
        id=topup.id,
        reference=topup.reference,
        amount_ngn=format_kobo(topup.amount_kobo),
        credited_amount_ngn=(
            format_kobo(topup.credited_kobo) if topup.credited_kobo is not None else None
        ),
        currency=topup.currency,
        status=topup.status,
        checkout_id=topup.bachs_checkout_id,
        checkout_url=topup.checkout_url,
        expires_at=topup.expires_at,
        created_at=topup.created_at,
    )


def transaction_dto(txn: WalletTransaction) -> dtos.WalletTransactionResponse:
    return dtos.WalletTransactionResponse(
        id=txn.id,
        type=txn.type,
        amount_ngn=format_kobo(txn.amount_kobo),
        balance_after_ngn=format_kobo(txn.balance_after_kobo),
        reference=txn.reference,
        lesson_id=txn.lesson_id,
        created_at=txn.created_at,
    )
