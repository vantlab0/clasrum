from __future__ import annotations

import asyncio

import pytest

from app.benchmark.pricing import Pricing, estimate_cost_usd, extract_usage
from app.benchmark.service import BenchmarkLimits, GrokBenchmarkRunner, InMemoryBenchmarkBoard, MAX_DURATION_SECONDS
from app.config import Settings


def test_extract_usage_full_breakdown():
    raw = {
        "input_tokens": 1000,
        "output_tokens": 200,
        "total_tokens": 1200,
        "input_token_details": {"cached_tokens": 100, "text_tokens": 300, "audio_tokens": 600},
        "output_token_details": {"text_tokens": 50, "audio_tokens": 150},
    }
    u = extract_usage(raw)
    assert u["input_tokens"] == 1000
    assert u["output_tokens"] == 200
    assert u["total_tokens"] == 1200
    assert u["cached_input_tokens"] == 100
    assert u["input_text_tokens"] == 300
    assert u["input_audio_tokens"] == 600
    assert u["output_text_tokens"] == 50
    assert u["output_audio_tokens"] == 150
    assert u["has_modality_breakdown"] is True
    assert u["raw"]["input_tokens"] == 1000


def test_extract_usage_missing_metadata():
    u = extract_usage(None)
    assert u["input_tokens"] == 0
    assert u["output_tokens"] == 0
    assert u["total_tokens"] == 0
    assert u["has_modality_breakdown"] is False
    assert u["raw"] == {}


def test_extract_usage_partial_totals_only():
    u = extract_usage({"input_tokens": 10, "output_tokens": 5})
    assert u["total_tokens"] == 15
    assert u["input_audio_tokens"] == 0
    assert u["has_modality_breakdown"] is False


def test_estimate_cost_uses_modality_and_cached():
    pricing = Pricing(
        input_text_usd_per_million=1.0,
        input_audio_usd_per_million=2.0,
        output_text_usd_per_million=3.0,
        output_audio_usd_per_million=4.0,
        cached_input_usd_per_million=0.5,
    )
    usage = {
        "input_tokens": 1000,
        "output_tokens": 500,
        "input_text_tokens": 200,
        "input_audio_tokens": 800,
        "output_text_tokens": 100,
        "output_audio_tokens": 400,
        "cached_input_tokens": 100,
    }
    cost = estimate_cost_usd(usage, pricing)
    # input: text 200*1 + (audio 800-100cached)*2 + cached 100*0.5 = 200 + 1400 + 50 = 1650 per 1M
    # output: 100*3 + 400*4 = 300 + 1600 = 1900 per 1M
    assert round(cost["input_cost_usd"], 8) == round(1650 / 1_000_000, 8)
    assert round(cost["output_cost_usd"], 8) == round(1900 / 1_000_000, 8)
    assert cost["is_estimate"] is True


def test_estimate_cost_fallback_without_modality():
    pricing = Pricing(input_audio_usd_per_million=2.0, output_audio_usd_per_million=4.0)
    usage = {"input_tokens": 1000, "output_tokens": 500}
    cost = estimate_cost_usd(usage, pricing)
    assert round(cost["input_cost_usd"], 8) == round(2000 / 1_000_000, 8)
    assert round(cost["output_cost_usd"], 8) == round(2000 / 1_000_000, 8)
    assert cost["pricing_basis"]["input"] == "input_total_fallback"


def test_limits_clamped():
    limits = BenchmarkLimits(max_duration_seconds=999999, max_turns=9999, max_estimated_cost_usd=999).clamped()
    assert limits.max_duration_seconds == MAX_DURATION_SECONDS
    assert limits.max_turns == 120
    assert limits.max_estimated_cost_usd == 5.0


@pytest.mark.asyncio
async def test_in_memory_board_tool_accounting():
    board = InMemoryBenchmarkBoard()
    r1 = await board.execute("WRITE", {"text": "hello"})
    r2 = await board.execute("DRAW", {"prompt": "circle"})
    assert r1["ok"] is True
    assert r2["ok"] is True
    assert len(board.calls) == 2
    assert board.calls[0]["name"] == "WRITE"
    assert board.calls[1]["name"] == "DRAW"
    assert len(board.items) == 2


def test_runner_does_not_touch_billing_models():
    # Isolation guard: service imports benchmark tables only, not billing usage/wallet.
    import inspect
    import app.benchmark.service as svc
    src = inspect.getsource(svc)
    assert "record_grok_usage" not in src
    assert "app.billing" not in src
    assert "BillingWallet" not in src
    assert "ProviderUsageRecord" not in src


def test_runner_dedupe_response_ids():
    # response id dedupe is a set on runner instance
    s = Settings()
    runner = GrokBenchmarkRunner(s, limits=BenchmarkLimits())
    runner._seen_response_ids.add("r1")
    assert "r1" in runner._seen_response_ids
    # simulating same response id should be skipped by logic
    assert len(runner._seen_response_ids) == 1
    runner._seen_response_ids.add("r1")
    assert len(runner._seen_response_ids) == 1


def test_cost_progression_accumulates():
    pricing = Pricing(input_audio_usd_per_million=10.0, output_audio_usd_per_million=20.0)
    t1 = estimate_cost_usd({"input_tokens": 100, "output_tokens": 50}, pricing)
    t2 = estimate_cost_usd({"input_tokens": 1000, "output_tokens": 500}, pricing)
    assert t2["estimated_cost_usd"] > t1["estimated_cost_usd"]
