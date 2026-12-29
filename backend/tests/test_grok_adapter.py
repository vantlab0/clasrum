"""Grok Live Voice adapter: handshake, audio, tools, interruption, reconnect."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest

from app.config import Settings
from app.voice.grok import (
    GrokHandshakeError,
    GrokNotConfigured,
    GrokSession,
    GrokSessionConfig,
    pcm16_samples_from_b64,
)


class FakeSocket:
    def __init__(self, incoming: list[dict] | None = None) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False
        for event in incoming or []:
            self.queue.put_nowait(json.dumps(event))

    def push(self, event: dict) -> None:
        self.queue.put_nowait(json.dumps(event))

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def recv(self) -> str:
        return await self.queue.get()

    async def close(self) -> None:
        self.closed = True


def _session_config(**overrides) -> GrokSessionConfig:
    values = dict(
        instructions="Teach the student.",
        tools=[
            {
                "type": "function",
                "name": "write_to_board",
                "description": "write",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
        voice="eve",
        model="grok-voice-latest",
        input_sample_rate=16000,
        output_sample_rate=24000,
        vad_silence_ms=700,
        vad_threshold=0.4,
    )
    values.update(overrides)
    return GrokSessionConfig(**values)


def _settings(**overrides) -> Settings:
    values = dict(
        grok_live_api_key="test-xai-key",
        grok_live_connect_timeout_seconds=1.0,
        grok_live_handshake_timeout_seconds=1.0,
    )
    values.update(overrides)
    return Settings(**values)


async def test_connect_sends_session_update_with_tools_and_vad() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "sess_1"}},
            {"type": "session.updated", "session": {"id": "sess_1"}},
        ]
    )
    captured: dict = {}

    async def connector(url, additional_headers=None):
        captured["url"] = url
        captured["headers"] = additional_headers
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()

    assert session.session_id == "sess_1"
    assert captured["url"].startswith("wss://api.x.ai/v1/realtime?model=grok-voice-latest")
    assert captured["headers"]["Authorization"] == "Bearer test-xai-key"
    assert fake.sent[0]["type"] == "session.update"
    payload = fake.sent[0]["session"]
    assert payload["instructions"] == "Teach the student."
    assert payload["voice"] == "eve"
    assert payload["tools"][0]["name"] == "write_to_board"
    assert payload["turn_detection"]["type"] == "server_vad"
    assert payload["turn_detection"]["silence_duration_ms"] == 700
    assert payload["turn_detection"]["prefix_padding_ms"] == 300
    # No negotiated echo in this handshake -> nothing captured yet.
    assert session.provider_turn_detection is None
    assert payload["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 16000}
    assert payload["audio"]["output"]["format"] == {"type": "audio/pcm", "rate": 24000}
    await session.close()


async def test_negotiated_turn_detection_echo_is_captured_and_verified() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "sess_1"}},
            {
                "type": "session.updated",
                "session": {
                    "id": "sess_1",
                    "turn_detection": {"type": "server_vad", "threshold": 0.4},
                },
            },
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    assert session.provider_turn_detection == {"type": "server_vad", "threshold": 0.4}
    await session.close()


async def test_negotiated_turn_detection_mismatch_fails_handshake() -> None:
    # The provider must never silently run manual turns while the lesson
    # layer advertises server_vad to Flutter.
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "sess_1"}},
            {
                "type": "session.updated",
                "session": {"id": "sess_1", "turn_detection": {"type": "manual"}},
            },
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    from app.voice.grok import GrokProtocolError

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    with pytest.raises(GrokProtocolError):
        await session.connect()


async def test_missing_api_key_is_a_clean_configuration_error() -> None:
    session = GrokSession(
        _settings(grok_live_api_key=""), config=_session_config(), connector=lambda *a, **k: asyncio.sleep(0)
    )
    with pytest.raises(GrokNotConfigured):
        await session.connect()


async def test_handshake_timeout_is_reported() -> None:
    fake = FakeSocket([{"type": "session.created", "session": {"id": "s"}}])

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(
        _settings(grok_live_handshake_timeout_seconds=0.05),
        config=_session_config(),
        connector=connector,
    )
    with pytest.raises(GrokHandshakeError):
        await session.connect()


async def test_audio_append_is_base64_pcm16() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "s"}},
            {"type": "session.updated", "session": {"id": "s"}},
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    await session.append_audio(b"\x01\x00\x02\x00")
    event = fake.sent[-1]
    assert event["type"] == "input_audio_buffer.append"
    assert base64.b64decode(event["audio"]) == b"\x01\x00\x02\x00"
    assert pcm16_samples_from_b64(event["audio"]) == 2
    await session.close()


async def test_tool_output_and_continuation() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "s"}},
            {"type": "session.updated", "session": {"id": "s"}},
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    await session.send_tool_output("call_1", '{"ok": true}', request_continuation=True)
    assert fake.sent[-2] == {
        "type": "conversation.item.create",
        "item": {
            "type": "function_call_output",
            "call_id": "call_1",
            "output": '{"ok": true}',
        },
    }
    assert fake.sent[-1] == {"type": "response.create"}
    await session.close()


async def test_iterate_yields_events_and_keeps_conversation_for_resumption() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "s"}},
            {"type": "session.updated", "session": {"id": "s"}},
            {"type": "conversation.created", "conversation": {"id": "conv_42"}},
            {"type": "response.output_audio.delta", "delta": "AAA=", "response_id": "r1"},
            {"type": "input_audio_buffer.speech_started", "item_id": "i1"},
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    events = []
    async for event in session.iterate():
        events.append(event["type"])
        if len(events) == 3:
            break
    assert events == [
        "conversation.created",
        "response.output_audio.delta",
        "input_audio_buffer.speech_started",
    ]
    assert session.conversation_id == "conv_42"
    assert GrokSession.audio_delta({"type": "response.output_audio.delta", "delta": "AAA="}) == "AAA="
    assert GrokSession.audio_delta({"type": "response.output_audio_transcript.delta", "delta": "hi"}) is None
    await session.close()


async def test_cancel_is_sent_on_interruption() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "s"}},
            {"type": "session.updated", "session": {"id": "s"}},
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    await session.cancel_response()
    assert fake.sent[-1] == {"type": "response.cancel"}
    await session.close()


async def test_reconnect_reuses_conversation_id() -> None:
    sockets = [
        FakeSocket(
            [
                {"type": "session.created", "session": {"id": "s1"}},
                {"type": "session.updated", "session": {"id": "s1"}},
            ]
        ),
        FakeSocket(
            [
                {"type": "session.created", "session": {"id": "s2"}},
                {"type": "session.updated", "session": {"id": "s2"}},
            ]
        ),
    ]
    urls: list[str] = []

    async def connector(url, additional_headers=None):
        urls.append(url)
        return sockets.pop(0)

    session = GrokSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    session.conversation_id = "conv_42"
    await session.reconnect()
    assert "conversation_id=conv_42" in urls[1]
    assert session.reconnect_attempts == 1
    await session.close()
