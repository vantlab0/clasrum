"""AI provider cost accounting (kept strictly separate from customer billing).

Every Grok response and Qwen DRAW request is recorded with tokens, model,
session and an integer-minor-unit cost. ``cost_kind`` clearly distinguishes an
**estimate** (derived from configured rates or the per-minute fallback) from an
**actual** provider-invoiced amount when the provider reports one. Customer
wallet debits never read these rows, and the admin report is the only surface
that exposes them.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.billing_models import BillingSession
from app.db.models import ProviderUsageRecord

logger = logging.getLogger(__name__)

PROVIDER_GROK = "grok"
PROVIDER_QWEN = "qwen"

COST_ESTIMATED = "estimated"
COST_ACTUAL = "actual"


def _per_million(tokens: int, cents_per_million: int) -> int:
    """Integer cents for [tokens] at a per-million rate (no floats)."""
    if tokens <= 0 or cents_per_million <= 0:
        return 0
    return (int(tokens) * int(cents_per_million)) // 1_000_000


def estimate_grok_cost_cents(
    *,
    input_tokens: int,
    output_tokens: int,
    elapsed_seconds: int,
    settings: Settings,
) -> tuple[int, str]:
    """Return (cents, cost_kind) for one Grok response."""
    token_cost = _per_million(
        input_tokens, settings.grok_input_usd_cents_per_million_tokens
    ) + _per_million(output_tokens, settings.grok_output_usd_cents_per_million_tokens)
    if token_cost > 0:
        return token_cost, COST_ESTIMATED
    if elapsed_seconds > 0 and settings.grok_estimated_cost_per_minute_usd_cents > 0:
        return (
            (int(elapsed_seconds) * int(settings.grok_estimated_cost_per_minute_usd_cents)) // 60,
            COST_ESTIMATED,
        )
    return 0, COST_ESTIMATED


def estimate_qwen_cost_cents(
    *, input_tokens: int, output_tokens: int, settings: Settings
) -> tuple[int, str]:
    cost = _per_million(
        input_tokens, settings.qwen_input_usd_cents_per_million_tokens
    ) + _per_million(output_tokens, settings.qwen_output_usd_cents_per_million_tokens)
    return cost, COST_ESTIMATED


async def record_grok_usage(
    db: AsyncSession,
    *,
    student_id: str,
    lesson_id: str | None,
    session_id: str | None,
    model: str,
    usage: dict[str, Any],
    elapsed_seconds: int,
    settings: Settings,
    request_id: str | None = None,
) -> ProviderUsageRecord:
    input_tokens = _opt_int(usage.get("input_tokens"))
    output_tokens = _opt_int(usage.get("output_tokens"))
    total_tokens = _opt_int(usage.get("total_tokens"))
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    input_details = _usage_details(usage, "input_tokens_details") or _usage_details(usage, "input_token_details")
    output_details = _usage_details(usage, "output_tokens_details") or _usage_details(usage, "output_token_details")
    input_text_tokens = _opt_int(input_details.get("text_tokens")) if "text_tokens" in input_details else None
    input_audio_tokens = _opt_int(input_details.get("audio_tokens")) if "audio_tokens" in input_details else None
    output_text_tokens = _opt_int(output_details.get("text_tokens")) if "text_tokens" in output_details else None
    output_audio_tokens = _opt_int(output_details.get("audio_tokens")) if "audio_tokens" in output_details else None
    cached_tokens = _usage_cached_tokens(usage, input_details, output_details)
    if usage.get("cost_minor") is not None:
        try:
            cost = int(usage["cost_minor"])
            kind = COST_ACTUAL
        except Exception:
            cost, kind = estimate_grok_cost_cents(
                input_tokens=int(input_tokens or 0),
                output_tokens=int(output_tokens or 0),
                elapsed_seconds=elapsed_seconds,
                settings=settings,
            )
    else:
        cost, kind = estimate_grok_cost_cents(
            input_tokens=int(input_tokens or 0),
            output_tokens=int(output_tokens or 0),
            elapsed_seconds=elapsed_seconds,
            settings=settings,
        )
    record = ProviderUsageRecord(
        student_id=student_id,
        lesson_id=lesson_id,
        provider=PROVIDER_GROK,
        model=model,
        purpose="tutoring",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        input_text_tokens=input_text_tokens,
        input_audio_tokens=input_audio_tokens,
        output_text_tokens=output_text_tokens,
        output_audio_tokens=output_audio_tokens,
        cached_tokens=cached_tokens,
        audio_seconds=float(elapsed_seconds),
        requests=1,
        failures=0,
        cost_minor=cost,
        cost_currency="USD",
        cost_kind=kind,
        request_id=request_id,
        billing_session_id=session_id,
        detail={"usage": usage},
    )
    db.add(record)
    if session_id:
        column = (
            BillingSession.cost_actual_minor if kind == COST_ACTUAL
            else BillingSession.cost_estimate_minor
        )
        await db.execute(
            update(BillingSession)
            .where(BillingSession.id == session_id)
            .values(**{column.key: column + cost})
        )
    await db.flush()
    return record


async def record_qwen_usage(
    db: AsyncSession,
    *,
    student_id: str,
    lesson_id: str | None,
    session_id: str | None,
    model: str,
    input_tokens: int,
    output_tokens: int,
    requests: int = 1,
    request_id: str | None = None,
    settings: Settings,
) -> ProviderUsageRecord:
    cost, kind = estimate_qwen_cost_cents(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        settings=settings,
    )
    record = ProviderUsageRecord(
        student_id=student_id,
        lesson_id=lesson_id,
        provider=PROVIDER_QWEN,
        model=model,
        purpose="drawing",
        input_tokens=int(input_tokens),
        output_tokens=int(output_tokens),
        requests=max(1, int(requests)),
        cost_minor=cost,
        cost_currency="USD",
        cost_kind=kind,
        request_id=request_id,
        billing_session_id=session_id,
        detail={},
    )
    db.add(record)
    await db.flush()
    return record


def _usage_details(usage: dict[str, Any], key: str) -> dict[str, int]:
    raw = usage.get(key)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for name in ("text_tokens", "audio_tokens", "cached_tokens"):
        value = raw.get(name)
        if value is None or isinstance(value, bool):
            continue
        try:
            out[name] = max(0, int(value))
        except Exception:
            pass
    return out


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(0, int(value))
    except Exception:
        return None


def _usage_cached_tokens(usage: dict[str, Any], input_details: dict[str, int], output_details: dict[str, int]) -> int | None:
    for source in (usage, input_details, output_details):
        if not isinstance(source, dict):
            continue
        for key in ("cached_tokens", "cache_read_input_tokens", "cached_input_tokens"):
            value = _opt_int(source.get(key))
            if value is not None:
                return value
    return None


def _realtime_cost(
    *,
    usage: dict[str, Any],
    input_tokens: int | None,
    output_tokens: int | None,
    settings: Settings,
) -> tuple[int, str]:
    if usage.get("cost_minor") is not None:
        try:
            return int(usage["cost_minor"]), COST_ACTUAL
        except Exception:
            pass
    cost, kind = estimate_qwen_cost_cents(
        input_tokens=int(input_tokens or 0),
        output_tokens=int(output_tokens or 0),
        settings=settings,
    )
    return cost, kind


async def record_qwen_realtime_usage(
    db: AsyncSession,
    *,
    student_id: str,
    lesson_id: str | None,
    session_id: str | None,
    model: str,
    usage: dict[str, Any],
    elapsed_seconds: int = 0,
    settings: Settings,
    request_id: str | None = None,
) -> ProviderUsageRecord:
    input_tokens = _opt_int(usage.get("input_tokens"))
    output_tokens = _opt_int(usage.get("output_tokens"))
    total_tokens = _opt_int(usage.get("total_tokens"))
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    input_details = _usage_details(usage, "input_tokens_details") or _usage_details(usage, "input_token_details")
    output_details = _usage_details(usage, "output_tokens_details") or _usage_details(usage, "output_token_details")
    input_text_tokens = _opt_int(input_details.get("text_tokens")) if "text_tokens" in input_details else None
    input_audio_tokens = _opt_int(input_details.get("audio_tokens")) if "audio_tokens" in input_details else None
    output_text_tokens = _opt_int(output_details.get("text_tokens")) if "text_tokens" in output_details else None
    output_audio_tokens = _opt_int(output_details.get("audio_tokens")) if "audio_tokens" in output_details else None
    cached_tokens = _usage_cached_tokens(usage, input_details, output_details)
    cost, kind = _realtime_cost(usage=usage, input_tokens=input_tokens, output_tokens=output_tokens, settings=settings)
    record = ProviderUsageRecord(
        student_id=student_id,
        lesson_id=lesson_id,
        provider=PROVIDER_QWEN,
        model=model,
        purpose="tutoring",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        input_text_tokens=input_text_tokens,
        input_audio_tokens=input_audio_tokens,
        output_text_tokens=output_text_tokens,
        output_audio_tokens=output_audio_tokens,
        cached_tokens=cached_tokens,
        audio_seconds=float(max(0, int(elapsed_seconds))),
        requests=1,
        failures=0,
        cost_minor=cost,
        cost_currency="USD",
        cost_kind=kind,
        request_id=request_id,
        billing_session_id=session_id,
        detail={"usage": usage},
    )
    db.add(record)
    if session_id and cost:
        column = (
            BillingSession.cost_actual_minor if kind == COST_ACTUAL
            else BillingSession.cost_estimate_minor
        )
        await db.execute(
            update(BillingSession)
            .where(BillingSession.id == session_id)
            .values(**{column.key: column + cost})
        )
    await db.flush()
    return record


__all__ = [
    "COST_ACTUAL",
    "COST_ESTIMATED",
    "PROVIDER_GROK",
    "PROVIDER_QWEN",
    "estimate_grok_cost_cents",
    "estimate_qwen_cost_cents",
    "record_grok_usage",
    "record_qwen_realtime_usage",
    "record_qwen_usage",
]
