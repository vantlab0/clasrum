"""Provider VAD contract: what Grok negotiates is what Flutter is told.

Regression coverage for the always-on microphone bug: the Grok session was
configured (and negotiated) with ``server_vad`` while ``session.ready`` /
``mic.unlock`` advertised ``turn_detection: "manual"`` to Flutter, so the
client stopped the physical recorder whenever the tutor started speaking.
"""
from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.voice.grok import GrokSessionConfig
from app.voice.lesson import LessonVoiceSession


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class FakeGrok:
    def __init__(self, *, server_vad: bool) -> None:
        self.config = GrokSessionConfig(
            instructions="Teach.", server_vad=server_vad
        )
        self.calls: list[str] = []
        self.is_connected = True

    async def commit_audio(self) -> None:
        self.calls.append("commit")

    async def request_response(self) -> None:
        self.calls.append("response.create")


def _bare_session() -> LessonVoiceSession:
    session = object.__new__(LessonVoiceSession)
    session.lesson_id = "lesson-1"
    session.student_id = "student-1"
    session.lease_id = "lease-1"
    session.settings = Settings()
    session._student_turn_open = False
    session.provider_name = "grok"
    return session


async def test_session_ready_advertises_negotiated_server_vad() -> None:
    session = _bare_session()
    session.websocket = FakeWebSocket()
    await session._send_session_ready({"board": {}, "cursor": 0, "detail": {}})

    ready, unlock = session.websocket.sent
    assert ready["type"] == "session.ready"
    assert ready["audio"]["turn_detection"] == "server_vad"
    assert unlock["type"] == "mic.unlock"
    assert unlock["turn_detection"] == "server_vad"


async def test_submitted_audio_stop_does_not_double_commit_under_provider_vad() -> None:
    session = _bare_session()
    session.websocket = FakeWebSocket()
    session.grok = FakeGrok(server_vad=True)
    session.realtime = session.grok

    await session._handle_client_text(
        json.dumps({"type": "audio.stop", "submitted": True})
    )
    # Provider server_vad owns the commit + response.create on speech end.
    assert session.grok.calls == []
    assert session._student_turn_open is False


async def test_submitted_audio_stop_commits_in_manual_mode_only() -> None:
    session = _bare_session()
    session.websocket = FakeWebSocket()
    session.grok = FakeGrok(server_vad=False)
    session.realtime = session.grok

    await session._handle_client_text(
        json.dumps({"type": "audio.stop", "submitted": True})
    )
    assert session.grok.calls == ["commit", "response.create"]


async def test_manual_mode_session_payload_has_no_turn_detection() -> None:
    from app.voice.grok import GrokSession

    session = GrokSession(
        Settings(grok_live_api_key="k"),
        config=GrokSessionConfig(instructions="Teach.", server_vad=False),
    )
    assert session.session_payload()["turn_detection"] is None


async def test_server_vad_payload_uses_only_official_fields() -> None:
    from app.voice.grok import GrokSession

    session = GrokSession(
        Settings(grok_live_api_key="k"),
        config=GrokSessionConfig(instructions="Teach.", server_vad=True),
    )
    td = session.session_payload()["turn_detection"]
    assert td["type"] == "server_vad"
    # Official xAI RealtimeTurnDetection fields only — no invented
    # semantic_vad/eagerness/interrupt_response fields.
    assert set(td) <= {
        "type",
        "threshold",
        "prefix_padding_ms",
        "silence_duration_ms",
        "idle_timeout_ms",
    }
    assert "semantic_vad" not in td.values()
    assert "interrupt_response" not in td
