"""Administrative revenue and AI-cost report (never exposed to customers).

Revenue and provider costs are reported in integer minor units and grouped by
currency -- currencies are never summed into one another. Contribution is only
computed for USD, where provider costs are denominated.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.billing_models import BillingPayment, BillingSession
from app.db.models import ProviderUsageRecord


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _rate(numerator: int, denominator_seconds: int) -> float | None:
    if denominator_seconds <= 0:
        return None
    hours = denominator_seconds / 3600.0
    if hours <= 0:
        return None
    return round(numerator / 100.0 / hours, 4)  # dollars per tutoring hour


async def build_usage_report(
    db: AsyncSession,
    settings: Settings,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, Any]:
    since = _as_aware(since)
    until = _as_aware(until)

    def payment_window(stmt):
        if since is not None:
            stmt = stmt.where(BillingPayment.created_at >= since)
        if until is not None:
            stmt = stmt.where(BillingPayment.created_at <= until)
        return stmt

    revenue_rows = (
        await db.execute(
            payment_window(
                select(
                    BillingPayment.kind,
                    BillingPayment.plan_code,
                    BillingPayment.currency,
                    func.count(BillingPayment.id),
                    func.coalesce(func.sum(BillingPayment.amount_minor), 0),
                    func.coalesce(func.sum(BillingPayment.tax_minor), 0),
                ).where(BillingPayment.status == "paid")
            ).group_by(
                BillingPayment.kind, BillingPayment.plan_code, BillingPayment.currency
            )
        )
    ).all()
    revenue = [
        {
            "kind": row[0],
            "plan_code": row[1],
            "currency": row[2],
            "payments": int(row[3] or 0),
            "amount_minor": int(row[4] or 0),
            "tax_minor": int(row[5] or 0),
        }
        for row in revenue_rows
    ]
    revenue_by_currency: dict[str, int] = {}
    for item in revenue:
        revenue_by_currency[item["currency"]] = (
            revenue_by_currency.get(item["currency"], 0) + item["amount_minor"]
        )

    usage_stmt = select(
        ProviderUsageRecord.provider,
        ProviderUsageRecord.model,
        ProviderUsageRecord.cost_kind,
        ProviderUsageRecord.cost_currency,
        func.count(ProviderUsageRecord.id),
        func.coalesce(func.sum(ProviderUsageRecord.input_tokens), 0),
        func.coalesce(func.sum(ProviderUsageRecord.output_tokens), 0),
        func.coalesce(func.sum(ProviderUsageRecord.cost_minor), 0),
    )
    if since is not None:
        usage_stmt = usage_stmt.where(ProviderUsageRecord.created_at >= since)
    if until is not None:
        usage_stmt = usage_stmt.where(ProviderUsageRecord.created_at <= until)
    usage_rows = (
        await db.execute(
            usage_stmt.group_by(
                ProviderUsageRecord.provider,
                ProviderUsageRecord.model,
                ProviderUsageRecord.cost_kind,
                ProviderUsageRecord.cost_currency,
            )
        )
    ).all()
    provider_costs = [
        {
            "provider": row[0],
            "model": row[1],
            "cost_kind": row[2],
            "currency": row[3],
            "requests": int(row[4] or 0),
            "input_tokens": int(row[5] or 0),
            "output_tokens": int(row[6] or 0),
            "cost_minor": int(row[7] or 0),
        }
        for row in usage_rows
    ]

    grok_cost_usd = sum(
        item["cost_minor"] for item in provider_costs
        if item["provider"] == "grok" and item["currency"] == "USD"
    )
    qwen_cost_usd = sum(
        item["cost_minor"] for item in provider_costs
        if item["provider"] == "qwen" and item["currency"] == "USD"
    )

    session_stmt = select(
        func.count(BillingSession.id),
        func.coalesce(func.sum(BillingSession.seconds_billed), 0),
        func.coalesce(func.sum(BillingSession.cost_estimate_minor), 0),
        func.coalesce(func.sum(BillingSession.cost_actual_minor), 0),
    )
    if since is not None:
        session_stmt = session_stmt.where(BillingSession.started_at >= since)
    if until is not None:
        session_stmt = session_stmt.where(BillingSession.started_at <= until)
    sessions, billed_seconds, estimated_cost, actual_cost = (
        await db.execute(session_stmt)
    ).one()
    billed_seconds = int(billed_seconds or 0)

    top_users = (
        await db.execute(
            select(
                ProviderUsageRecord.student_id,
                func.coalesce(func.sum(ProviderUsageRecord.cost_minor), 0),
                func.count(ProviderUsageRecord.id),
            )
            .where(ProviderUsageRecord.student_id.is_not(None))
            .group_by(ProviderUsageRecord.student_id)
            .order_by(func.sum(ProviderUsageRecord.cost_minor).desc())
            .limit(10)
        )
    ).all()
    top_sessions = (
        await db.execute(
            select(
                BillingSession.id,
                BillingSession.student_id,
                BillingSession.lesson_id,
                BillingSession.seconds_billed,
                BillingSession.cost_estimate_minor,
                BillingSession.cost_actual_minor,
            )
            .order_by(BillingSession.seconds_billed.desc())
            .limit(10)
        )
    ).all()

    average_session = (
        (billed_seconds / int(sessions)) if sessions else 0
    )
    unusual = (
        await db.execute(
            select(
                BillingSession.id,
                BillingSession.student_id,
                BillingSession.seconds_billed,
                BillingSession.cost_estimate_minor,
            )
            .where(
                (BillingSession.seconds_billed > max(3600, average_session * 3))
                | (BillingSession.cost_estimate_minor > 500)
            )
            .order_by(BillingSession.seconds_billed.desc())
            .limit(20)
        )
    ).all()

    usd_revenue = revenue_by_currency.get("USD", 0)
    infrastructure = int(settings.billing_infrastructure_cost_usd_cents or 0)
    gross_contribution = usd_revenue - grok_cost_usd - qwen_cost_usd - infrastructure
    return {
        "window": {
            "since": since.isoformat() if since else None,
            "until": until.isoformat() if until else None,
        },
        "revenue": {
            "by_currency": revenue_by_currency,
            "by_product": revenue,
        },
        "ai_costs": {
            "grok_usd_cents": grok_cost_usd,
            "qwen_usd_cents": qwen_cost_usd,
            "total_usd_cents": grok_cost_usd + qwen_cost_usd,
            "by_provider": provider_costs,
        },
        "tutoring": {
            "sessions": int(sessions or 0),
            "billed_seconds": billed_seconds,
            "billed_hours": round(billed_seconds / 3600.0, 3),
            "average_session_seconds": round(average_session, 1),
            "estimated_session_cost_usd_cents": int(estimated_cost or 0),
            "actual_session_cost_usd_cents": int(actual_cost or 0),
        },
        "unit_economics_usd": {
            "revenue_per_tutoring_hour": _rate(usd_revenue, billed_seconds),
            "grok_cost_per_tutoring_hour": _rate(grok_cost_usd, billed_seconds),
            "qwen_cost_per_tutoring_hour": _rate(qwen_cost_usd, billed_seconds),
            "ai_cost_per_tutoring_hour": _rate(grok_cost_usd + qwen_cost_usd, billed_seconds),
            "infrastructure_usd_cents": infrastructure,
            "gross_contribution_usd_cents": gross_contribution,
        },
        "most_expensive_users": [
            {"student_id": row[0], "cost_minor": int(row[1] or 0), "requests": int(row[2] or 0)}
            for row in top_users
        ],
        "most_expensive_sessions": [
            {
                "session_id": row[0], "student_id": row[1], "lesson_id": row[2],
                "seconds_billed": int(row[3] or 0),
                "estimated_cost_minor": int(row[4] or 0),
                "actual_cost_minor": int(row[5] or 0),
            }
            for row in top_sessions
        ],
        "unusual_usage": [
            {
                "session_id": row[0], "student_id": row[1],
                "seconds_billed": int(row[2] or 0),
                "estimated_cost_minor": int(row[3] or 0),
            }
            for row in unusual
        ],
    }


__all__ = ["build_usage_report"]
