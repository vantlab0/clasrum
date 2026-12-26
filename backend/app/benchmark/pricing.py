"""Grok Voice Agent pricing assumptions (explicit, not fabricated as provider invoice).

Defaults are configurable. The dashboard/report must show these assumptions.
Official source to verify: https://x.ai/api#pricing (xAI API pricing).
As of 2026-12, xAI's published Grok Voice Agent API pricing has been documented
as token-based; rates vary by modality. Because rates may change, operators
should confirm and override via env/settings before making business decisions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# Conservative placeholder defaults (USD per 1M tokens). Set to 0 to force
# explicit configuration; dashboard labels them as "not configured / assumption".
# Operators can override through benchmark request or env-backed settings.
DEFAULT_PRICING = {
    "source_url": "https://x.ai/api#pricing",
    "source_note": "Verify against official xAI pricing for the configured Grok voice model before business decisions. Defaults are 0 (unconfigured) to avoid fabricating costs.",
    "model": "grok-voice-latest",
    "input_text_usd_per_million": 0.0,
    "input_audio_usd_per_million": 0.0,
    "output_text_usd_per_million": 0.0,
    "output_audio_usd_per_million": 0.0,
    "cached_input_usd_per_million": 0.0,
}


@dataclass
class Pricing:
    source_url: str = DEFAULT_PRICING["source_url"]
    source_note: str = DEFAULT_PRICING["source_note"]
    model: str = DEFAULT_PRICING["model"]
    input_text_usd_per_million: float = 0.0
    input_audio_usd_per_million: float = 0.0
    output_text_usd_per_million: float = 0.0
    output_audio_usd_per_million: float = 0.0
    cached_input_usd_per_million: float = 0.0

    @classmethod
    def from_settings(cls, settings: Any) -> "Pricing":
        # Reuse existing configured token rates when specific modality rates are unknown.
        in_rate = float(getattr(settings, "grok_input_usd_cents_per_million_tokens", 0) or 0) / 100.0
        out_rate = float(getattr(settings, "grok_output_usd_cents_per_million_tokens", 0) or 0) / 100.0
        return cls(
            model=str(getattr(settings, "grok_live_model", "grok-voice-latest") or "grok-voice-latest"),
            input_text_usd_per_million=in_rate,
            input_audio_usd_per_million=in_rate,
            output_text_usd_per_million=out_rate,
            output_audio_usd_per_million=out_rate,
            cached_input_usd_per_million=0.0,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_url": self.source_url,
            "source_note": self.source_note,
            "model": self.model,
            "input_text_usd_per_million": self.input_text_usd_per_million,
            "input_audio_usd_per_million": self.input_audio_usd_per_million,
            "output_text_usd_per_million": self.output_text_usd_per_million,
            "output_audio_usd_per_million": self.output_audio_usd_per_million,
            "cached_input_usd_per_million": self.cached_input_usd_per_million,
        }


def _num(v: Any) -> int:
    try:
        return max(0, int(v))
    except Exception:
        return 0


def extract_usage(usage: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract provider-reported usage without fabricating missing fields."""
    u = dict(usage or {})
    input_tokens = _num(u.get("input_tokens"))
    output_tokens = _num(u.get("output_tokens"))
    total_tokens = _num(u.get("total_tokens")) or (input_tokens + output_tokens)
    in_details = u.get("input_token_details") if isinstance(u.get("input_token_details"), Mapping) else {}
    out_details = u.get("output_token_details") if isinstance(u.get("output_token_details"), Mapping) else {}
    cached = _num(in_details.get("cached_tokens"))
    text_in = _num(in_details.get("text_tokens"))
    audio_in = _num(in_details.get("audio_tokens"))
    text_out = _num(out_details.get("text_tokens"))
    audio_out = _num(out_details.get("audio_tokens"))
    # Some providers use different keys; capture but don't guess.
    if not cached:
        cached = _num(u.get("cached_input_tokens"))
    known = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cached_input_tokens": cached,
        "input_text_tokens": text_in,
        "input_audio_tokens": audio_in,
        "output_text_tokens": text_out,
        "output_audio_tokens": audio_out,
    }
    # If modality breakdown missing but totals exist, leave modality zeros and mark unknown.
    known["has_modality_breakdown"] = bool(audio_in or audio_out or text_in or text_out)
    known["has_cached_breakdown"] = "cached_tokens" in in_details or "cached_input_tokens" in u
    known["raw"] = u
    return known


def estimate_cost_usd(usage: Mapping[str, Any], pricing: Pricing) -> dict[str, Any]:
    """Estimate USD cost from provider-reported tokens and explicit pricing.

    Uses modality-specific tokens when reported; otherwise falls back to total
    input/output token rates. Never fabricates provider-reported values.
    """
    in_text = _num(usage.get("input_text_tokens"))
    in_audio = _num(usage.get("input_audio_tokens"))
    out_text = _num(usage.get("output_text_tokens"))
    out_audio = _num(usage.get("output_audio_tokens"))
    cached = _num(usage.get("cached_input_tokens"))
    input_tokens = _num(usage.get("input_tokens"))
    output_tokens = _num(usage.get("output_tokens"))

    if in_text or in_audio:
        # avoid double-counting cached: treat cached as subset of input when known
        non_cached_audio = max(0, in_audio - cached) if cached and in_audio else in_audio
        input_cost = (in_text * pricing.input_text_usd_per_million + non_cached_audio * pricing.input_audio_usd_per_million + cached * pricing.cached_input_usd_per_million) / 1_000_000
        modality_basis = "modality_breakdown"
    else:
        non_cached = max(0, input_tokens - cached)
        # no modality split reported; use audio rate as conservative default for voice sessions when configured, else text
        in_rate = pricing.input_audio_usd_per_million or pricing.input_text_usd_per_million
        cached_rate = pricing.cached_input_usd_per_million or in_rate
        input_cost = (non_cached * in_rate + cached * cached_rate) / 1_000_000
        modality_basis = "input_total_fallback"

    if out_text or out_audio:
        output_cost = (out_text * pricing.output_text_usd_per_million + out_audio * pricing.output_audio_usd_per_million) / 1_000_000
        out_basis = "modality_breakdown"
    else:
        out_rate = pricing.output_audio_usd_per_million or pricing.output_text_usd_per_million
        output_cost = (output_tokens * out_rate) / 1_000_000
        out_basis = "output_total_fallback"

    total = input_cost + output_cost
    return {
        "estimated_cost_usd": round(total, 8),
        "input_cost_usd": round(input_cost, 8),
        "output_cost_usd": round(output_cost, 8),
        "pricing_basis": {"input": modality_basis, "output": out_basis},
        "pricing": pricing.as_dict(),
        "is_estimate": True,
        "disclaimer": "Estimated from configured pricing assumptions and provider-reported token counts; not a provider invoice.",
    }
