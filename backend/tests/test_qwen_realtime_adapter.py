"""Qwen Audio 3.1 Realtime adapter: handshake, audio, tools, reconnect."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest

from app.config import Settings
from app.voice.qwen_realtime import (
    QwenRealtimeHandshakeError,
    QwenRealtimeNotConfigured,
    QwenRealtimeSession,
    QwenRealtimeSessionConfig,
    pcm16_samples_from_b64,
)


class FakeSocket:
    def __init__(self, incoming: list[dict] | None = None) -> None:
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed = False
        for event in incoming or []:
            self.queue.put_nowait(json.dumps(event))

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def recv(self) -> str:
        return await self.queue.get()

    async def close(self) -> None:
        self.closed = True


def _session_config(**overrides) -> QwenRealtimeSessionConfig:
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
        voice="David_v3.1",
        model="qwen-audio-3.1-realtime-flash",
        input_sample_rate=16000,
        output_sample_rate=24000,
        turn_detection="smart_turn_v2",
    )
    values.update(overrides)
    return QwenRealtimeSessionConfig(**values)


def _settings(**overrides) -> Settings:
    values = dict(
        qwen_realtime_api_key="test-qwen-key",
        qwen_realtime_base_url="wss://example.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/realtime",
        qwen_realtime_connect_timeout_seconds=1.0,
        qwen_realtime_handshake_timeout_seconds=1.0,
    )
    values.update(overrides)
    return Settings(**values)


async def test_connect_sends_session_update_with_tools_and_smart_turn() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "sess_1"}},
            {"type": "session.updated", "session": {"id": "sess_1", "turn_detection": {"type": "smart_turn_v2"}}},
        ]
    )
    captured: dict = {}

    async def connector(url, additional_headers=None):
        captured["url"] = url
        captured["headers"] = additional_headers
        return fake

    session = QwenRealtimeSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()

    assert session.session_id == "sess_1"
    assert "model=qwen-audio-3.1-realtime-flash" in captured["url"]
    assert captured["headers"]["Authorization"] == "Bearer test-qwen-key"
    assert fake.sent[0]["type"] == "session.update"
    payload = fake.sent[0]["session"]
    assert payload["instructions"] == "Teach the student."
    assert payload["voice"] == "David_v3.1"
    assert payload["tools"][0]["name"] == "write_to_board"
    assert payload["turn_detection"]["type"] == "smart_turn_v2"
    assert payload["modalities"] == ["audio", "text"]
    assert payload["input_audio_format"] == "pcm"
    assert payload["output_audio_format"] == "pcm"
    assert session.provider_turn_detection == {"type": "smart_turn_v2"}
    await session.close()


async def test_append_audio_and_tool_output_and_request_response() -> None:
    fake = FakeSocket(
        [
            {"type": "session.created", "session": {"id": "sess_1"}},
            {"type": "session.updated", "session": {"id": "sess_1"}},
        ]
    )

    async def connector(url, additional_headers=None):
        return fake

    session = QwenRealtimeSession(_settings(), config=_session_config(), connector=connector)
    await session.connect()
    await session.append_audio(b"\x00\x01\x02\x03")
    await session.send_tool_output("call_1", '{"ok": true}', request_continuation=True)
    await session.cancel_response()
    # session.update + append + function_call_output + response.create + response.cancel
    types = [m["type"] for m in fake.sent]
    assert "input_audio_buffer.append" in types
    assert "conversation.item.create" in types
    assert "response.create" in types
    assert "response.cancel" in types
    # tool output should include call_id and output
    tool_msg = next(m for m in fake.sent if m["type"] == "conversation.item.create" and m["item"].get("type") == "function_call_output")
    assert tool_msg["item"]["call_id"] == "call_1"
    await session.close()


async def test_not_configured_raises() -> None:
    session = QwenRealtimeSession(Settings(qwen_realtime_api_key="", qwen_api_key="", qwen_realtime_base_url=""), config=_session_config())
    with pytest.raises(QwenRealtimeNotConfigured):
        await session.connect()


async def test_pcm16_samples_from_b64() -> None:
    raw = (0).to_bytes(2, "little", signed=True) + (1024).to_bytes(2, "little", signed=True)
    samples = pcm16_samples_from_b64(base64.b64encode(raw).decode("ascii"))
    assert samples == [0, 1024]
