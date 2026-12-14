"""Subscription endpoints: overview, Bachs checkout, cancel-at-period-end."""
from __future__ import annotations

from fastapi import APIRouter

from app.config import get_settings
from app.contracts import dtos
from app.core import errors
from app.core.deps import CurrentStudent, DbSession
from app.payments import subscriptions as subscription_service

router = APIRouter(prefix="/subscription", tags=["subscription"])


def _require_payments_ready() -> None:
    settings = get_settings()
    if not settings.payments_ready:
        raise errors.payments_unavailable(
            "Subscriptions are not available right now. Please try again later."
        )


@router.get("/overview", response_model=dtos.SubscriptionOverview)
async def get_subscription_overview(
    student: CurrentStudent, db: DbSession
) -> dtos.SubscriptionOverview:
    return await subscription_service.overview_dto(db, student, get_settings())


@router.post("/checkout", response_model=dtos.SubscriptionCheckoutResponse)
async def create_subscription_checkout(
    student: CurrentStudent, db: DbSession
) -> dtos.SubscriptionCheckoutResponse:
    _require_payments_ready()
    result = await subscription_service.create_checkout(db, student)
    return dtos.SubscriptionCheckoutResponse(
        checkout_id=result.get("checkout_id"),
        checkout_url=result["checkout_url"],
        reference=result["reference"],
    )


@router.post("/cancel", response_model=dtos.SubscriptionOverview)
async def cancel_subscription(
    student: CurrentStudent, db: DbSession
) -> dtos.SubscriptionOverview:
    _require_payments_ready()
    await subscription_service.cancel_for_student(db, student)
    return await subscription_service.overview_dto(db, student, get_settings())
