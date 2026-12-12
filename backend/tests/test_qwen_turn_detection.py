"""Semantic VAD is the default provider turn detection; manual remains the
push-to-talk fallback (turn_detection null)."""
from __future__ import annotations

from app.config import Settings
from app.realtime.qwen_adapter import build_turn_detection


def test_default_turn_detection_is_semantic_vad() -> None:
    fields = Settings.model_fields
    assert fields["qwen_turn_detection"].default == "semantic_vad"
    assert fields["qwen_vad_silence_ms"].default == 900
    assert build_turn_detection(
        fields["qwen_turn_detection"].default,
        fields["qwen_vad_silence_ms"].default,
    )["type"] == "semantic_vad"


def test_manual_aliases_disable_server_turn_detection_fallback() -> None:
    for configured in ("manual", "", "none", "off", "disabled", "push_to_talk"):
        assert build_turn_detection(configured, 500) is None, configured


def test_semantic_vad_uses_provider_supported_payload() -> None:
    # Alibaba Cloud Model Studio Qwen-Omni-Realtime docs: semantic_vad is
    # supported for qwen3.8-omni-flash-realtime with threshold,
    # prefix_padding_ms and silence_duration_ms.
    assert build_turn_detection("semantic_vad", 500) == {
        "type": "semantic_vad",
        "threshold": 0.1,
        "prefix_padding_ms": 500,
        "silence_duration_ms": 900,
    }
    assert build_turn_detection("semantic_vad", 1200)["silence_duration_ms"] == 1200


def test_semantic_vad_ec_type_remains_available_but_not_default() -> None:
    assert build_turn_detection("semantic_vad_ec", 500) == {
        "type": "semantic_vad_ec",
        "threshold": -0.5,
        "prefix_padding_ms": 300,
        "silence_duration_ms": 600,
    }
    assert build_turn_detection("semantic_vad_ec", 1200)["silence_duration_ms"] == 1200
    assert build_turn_detection("manual", 500) is None


def test_server_vad_keeps_threshold_and_silence() -> None:
    assert build_turn_detection("server_vad", 750) == {
        "type": "server_vad",
        "threshold": 0.5,
        "silence_duration_ms": 750,
    }


def test_unknown_values_fail_closed_to_manual_mode() -> None:
    assert build_turn_detection("typo", 500) is None
