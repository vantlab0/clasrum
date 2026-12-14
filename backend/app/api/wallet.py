"""Wallet endpoints: balance overview, Bachs top-ups, ledger history."""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.config import get_settings
from app.contracts import dtos
from app.core import errors
from app.core.deps import CurrentStudent, DbSession
from app.payments import service as wallet_service
from app.payments.money import parse_ngn_to_kobo, parse_usd_to_cents

router = APIRouter(prefix="/wallet", tags=["wallet"])


def _require_payments_ready() -> None:
    settings = get_settings()
    if not settings.payments_ready:
        raise errors.payments_unavailable(
            "Wallet top-ups are not available right now. Please try again later."
        )


@router.get("/overview", response_model=dtos.WalletOverview)
async def get_wallet_overview(
    student: CurrentStudent, db: DbSession
) -> dtos.WalletOverview:
    wallet = await wallet_service.ensure_wallet(db, student.id)
    return wallet_service.overview_dto(wallet, get_settings())


@router.post("/topups", response_model=dtos.WalletTopupResponse)
async def create_topup(
    payload: dtos.CreateTopupRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.WalletTopupResponse:
    _require_payments_ready()
    currency = (payload.currency or "NGN").upper()
    if currency == "USD":
        try:
            amount_minor = parse_usd_to_cents(payload.amount_usd or "")
        except ValueError as exc:
            raise errors.invalid_arguments(str(exc), details={"field": "amount_usd"}) from exc
    else:
        try:
            amount_minor = parse_ngn_to_kobo(payload.amount_ngn or "")
        except ValueError as exc:
            raise errors.invalid_arguments(str(exc), details={"field": "amount_ngn"}) from exc
    topup = await wallet_service.create_topup(db, student, amount_minor, currency=currency)
    return wallet_service.topup_dto(topup)


@router.get("/topups/{topup_id}", response_model=dtos.WalletTopupResponse)
async def get_topup(
    topup_id: str, student: CurrentStudent, db: DbSession
) -> dtos.WalletTopupResponse:
    topup = await wallet_service.get_topup_for_student(db, student, topup_id)
    return wallet_service.topup_dto(topup)


@router.get("/transactions", response_model=dtos.WalletTransactionsResponse)
async def list_transactions(
    student: CurrentStudent,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dtos.WalletTransactionsResponse:
    rows, total = await wallet_service.list_transactions(
        db, student, limit=limit, offset=offset
    )
    return dtos.WalletTransactionsResponse(
        items=[wallet_service.transaction_dto(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )
