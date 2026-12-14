"""Semantic VAD EC is the default provider turn detection; manual remains the
push-to-talk fallback (turn_detection null).

Payloads are verified against Alibaba Cloud Model Studio's Qwen-Omni-Realtime
client-events reference (2026-11-19): for Qwen3.8-Omni-Flash-Realtime the
documented ``session.turn_detection`` fields are ``type`` (server_vad /
semantic_vad / semantic_vad_ec), ``threshold`` in [-1.0, 1.0] (default 0.5)
and ``silence_duration_ms`` in [200, 6000] (default 800). ``prefix_padding_ms``
is only a server-side default echoed in session.created/updated, not a
documented client input, so it must never be sent.
"""
from __future__ import annotations

import pytest

from app.config import Settings
from app.realtime.qwen_adapter import (
    build_turn_detection,
    echoed_turn_detection_type,
    validate_negotiated_turn_detection,
)


def test_default_turn_detection_is_semantic_vad_ec() -> None:
    fields = Settings.model_fields
    assert fields["qwen_turn_detection"].default == "semantic_vad_ec"
    assert fields["qwen_vad_silence_ms"].default == 900
    assert fields["qwen_vad_threshold"].default == 0.2
    assert build_turn_detection(
        fields["qwen_turn_detection"].default,
        fields["qwen_vad_silence_ms"].default,
        fields["qwen_vad_threshold"].default,
    ) == {
        "type": "semantic_vad_ec",
        "threshold": 0.2,
        "silence_duration_ms": 900,
    }


def test_manual_aliases_disable_server_turn_detection_fallback() -> None:
    for configured in ("manual", "", "none", "off", "disabled", "push_to_talk"):
        assert build_turn_detection(configured, 500) is None, configured


def test_semantic_vad_uses_provider_supported_payload() -> None:
    # Only documented client fields, values inside documented ranges.
    assert build_turn_detection("semantic_vad", 500) == {
        "type": "semantic_vad",
        "threshold": 0.1,
        "silence_duration_ms": 500,
    }
    assert build_turn_detection("semantic_vad", 1200)["silence_duration_ms"] == 1200


def test_semantic_vad_ec_payload_within_documented_ranges() -> None:
    assert build_turn_detection("semantic_vad_ec", 500) == {
        "type": "semantic_vad_ec",
        "threshold": 0.2,
        "silence_duration_ms": 500,
    }
    assert build_turn_detection("semantic_vad_ec", 1200)["silence_duration_ms"] == 1200
    assert build_turn_detection("manual", 500) is None


def test_semantic_vad_ec_threshold_is_configurable_and_clamped() -> None:
    assert build_turn_detection("semantic_vad_ec", 900, 0.45)["threshold"] == 0.45
    assert build_turn_detection("semantic_vad_ec", 900, -0.2)["threshold"] == -0.2
    # Out-of-range env values are clamped to the documented [-1.0, 1.0].
    assert build_turn_detection("semantic_vad_ec", 900, 9.0)["threshold"] == 1.0
    assert build_turn_detection("semantic_vad_ec", 900, -9.0)["threshold"] == -1.0


def test_silence_duration_is_clamped_to_documented_range() -> None:
    # Alibaba documents silence_duration_ms in [200, 6000]: out-of-range env
    # values must be clamped, never rendered verbatim (a 50ms value would
    # endpoint on every natural pause; 99999ms would stall turn-taking).
    assert build_turn_detection("semantic_vad_ec", 50)["silence_duration_ms"] == 200
    assert build_turn_detection("semantic_vad_ec", 99999)["silence_duration_ms"] == 6000
    assert build_turn_detection("semantic_vad", 50)["silence_duration_ms"] == 200
    assert build_turn_detection("server_vad", 99999)["silence_duration_ms"] == 6000


def test_server_vad_keeps_threshold_and_silence() -> None:
    assert build_turn_detection("server_vad", 750) == {
        "type": "server_vad",
        "threshold": 0.5,
        "silence_duration_ms": 750,
    }


def test_unknown_values_fail_closed_to_manual_mode() -> None:
    assert build_turn_detection("typo", 500) is None
    # LiveKit-style types are not documented Qwen turn_detection types and
    # must not be sent to DashScope.
    assert build_turn_detection("smart_turn", 500) is None
    assert build_turn_detection("smart_turn_v2", 500) is None


def test_negotiated_turn_detection_validation() -> None:
    requested = build_turn_detection("semantic_vad_ec", 900)
    echoed = {"type": "semantic_vad_ec", "threshold": -0.3, "silence_duration_ms": 900}
    assert validate_negotiated_turn_detection(requested, echoed) == "semantic_vad_ec"
    assert echoed_turn_detection_type(echoed) == "semantic_vad_ec"
    assert echoed_turn_detection_type(None) is None
    # Manual mode negotiates successfully only when the echo carries none.
    assert validate_negotiated_turn_detection(None, None) is None
    # A silent downgrade (or an unexpected VAD enable) must be rejected so
    # the hub never assumes the configured mode was accepted.
    with pytest.raises(ValueError):
        validate_negotiated_turn_detection(requested, {"type": "semantic_vad"})
    with pytest.raises(ValueError):
        validate_negotiated_turn_detection(requested, None)
    with pytest.raises(ValueError):
        validate_negotiated_turn_detection(None, {"type": "server_vad"})
