"""Lesson voice bridge: Grok events -> client protocol, tools, interruption."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from starlette.websockets import WebSocketState

from app.config import Settings
from app.voice.lesson import LessonVoiceHub, LessonVoiceSession
from app.voice.grok import GrokConnectionError


class FakeWebSocket:
    client_state = WebSocketState.CONNECTED
    query_params: dict[str, str] = {}

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self.incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def accept(self) -> None:
        return None

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def receive(self) -> dict[str, Any]:
        return await self.incoming.get()

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = True

    def types(self) -> list[str]:
        return [str(item.get("type")) for item in self.sent]


class FakeGrok:
    def __init__(self, events: list[dict[str, Any]] | None = None) -> None:
        self.is_connected = True
        self.events: list[dict[str, Any]] = list(events or [])
        self.audio: list[bytes] = []
        self.tool_outputs: list[tuple[str, str]] = []
        self.continuations = 0
        self.cancels = 0
        self.reconnects = 0
        self.closed = False
        self._raises: list[Exception | None] = []

    async def iterate(self):
        if self._raises:
            exc = self._raises.pop(0)
            if exc is not None:
                raise exc
        for event in self.events:
            yield event
        self.events = []

    async def append_audio(self, data: bytes) -> None:
        self.audio.append(data)

    async def send_tool_output(
        self, call_id: str, output: str, *, request_continuation: bool = True
    ) -> None:
        self.tool_outputs.append((call_id, output))

    async def request_response(self) -> None:
        self.continuations += 1

    async def cancel_response(self) -> None:
        self.cancels += 1

    async def close(self) -> None:
        self.closed = True

    async def reconnect(self) -> None:
        self.reconnects += 1
        self.is_connected = True


class FakeTools:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(
        self,
        db,
        lesson_id: str,
        name: str,
        arguments,
        *,
        call_id: str | None = None,
        source: str = "grok_tool",
        **kwargs,
    ) -> dict[str, Any]:
        self.calls.append(
            {"lesson_id": lesson_id, "name": name, "arguments": arguments, "call_id": call_id}
        )
        return {"ok": True, "event_id": "evt_test", "sequence": 3, "element_id": "el_test"}


def _settings(**overrides) -> Settings:
    values = dict(
        grok_live_api_key="test-key",
        grok_live_max_reconnect_attempts=1,
    )
    values.update(overrides)
    return Settings(**values)


def _session(lesson_id: str = "lesson-1") -> tuple[LessonVoiceSession, FakeWebSocket, FakeGrok]:
    ws = FakeWebSocket()
    session = LessonVoiceSession(
        websocket=ws,  # type: ignore[arg-type]
        lesson_id=lesson_id,
        hub=LessonVoiceHub(),
        settings=_settings(),
    )
    grok = FakeGrok()
    session.grok = grok  # type: ignore[assignment]
    session.tools = FakeTools()  # type: ignore[assignment]
    return session, ws, grok


async def _drain(session: LessonVoiceSession) -> None:
    tasks = list(session.tool_tasks)
    if tasks:
        await asyncio.gather(*tasks)


async def test_microphone_frames_reach_grok() -> None:
    session, _ws, grok = _session()
    await session._client_audio(b"\x01\x00\x02\x00")
    assert grok.audio == [b"\x01\x00\x02\x00"]


async def test_audio_delta_is_forwarded_with_sequence_and_response() -> None:
    session, ws, _grok = _session()
    session.active_response_id = "resp_1"
    await session._handle_grok_event(
        {"type": "response.output_audio.delta", "delta": "AAA="}
    )
    frame = ws.sent[-1]
    assert frame["type"] == "audio.delta"
    assert frame["data"] == "AAA="
    assert frame["sequence"] == 1
    assert frame["response_id"] == "resp_1"


async def test_function_call_is_parsed_executed_and_continued() -> None:
    session, _ws, grok = _session()
    session.active_response_id = "resp_1"
    await session._handle_grok_event(
        {
            "type": "response.output_item.added",
            "response_id": "resp_1",
            "item": {
                "type": "function_call",
                "id": "item_1",
                "call_id": "call_1",
                "name": "write_to_board",
            },
        }
    )
    await session._handle_grok_event(
        {
            "type": "response.function_call_arguments.done",
            "response_id": "resp_1",
            "call_id": "call_1",
            "arguments": json.dumps({"blocks": [{"kind": "heading", "text": "Hi"}]}),
        }
    )
    await _drain(session)
    tools = session.tools
    assert isinstance(tools, FakeTools)
    assert tools.calls and tools.calls[0]["name"] == "write_to_board"
    assert tools.calls[0]["call_id"] == "call_1"
    assert grok.tool_outputs and grok.tool_outputs[0][0] == "call_1"
    assert json.loads(grok.tool_outputs[0][1])["ok"] is True
    assert grok.continuations == 1


async def test_replayed_function_call_never_executes_twice() -> None:
    session, _ws, grok = _session()
    session.active_response_id = "resp_1"
    event = {
        "type": "response.function_call_arguments.done",
        "response_id": "resp_1",
        "call_id": "call_1",
        "name": "draw_on_board",
        "arguments": json.dumps({"description": "a labelled force diagram"}),
    }
    await session._handle_grok_event(event)
    await _drain(session)
    await session._handle_grok_event(dict(event))
    await _drain(session)
    tools = session.tools
    assert isinstance(tools, FakeTools)
    assert len(tools.calls) == 1
    assert len(grok.tool_outputs) == 2  # result re-sent for the replay


async def test_speech_started_interrupts_and_truncates_playback() -> None:
    session, ws, grok = _session()
    session.active_response_id = "resp_1"
    await session._handle_grok_event(
        {"type": "input_audio_buffer.speech_started", "item_id": "item_1"}
    )
    assert grok.cancels == 1
    assert "user.speech_started" in ws.types()
    assert "audio.truncated" in ws.types()
    truncated = next(m for m in ws.sent if m["type"] == "audio.truncated")
    assert truncated["response_id"] == "resp_1"


async def test_response_done_emits_audio_done_and_resets_active() -> None:
    session, ws, _grok = _session()
    session.active_response_id = "resp_1"
    await session._handle_grok_event(
        {
            "type": "response.done",
            "response": {"id": "resp_1", "usage": {"input_tokens": 4, "output_tokens": 2}},
        }
    )
    assert "audio.done" in ws.types()
    assert session.active_response_id is None


async def test_grok_loop_reconnects_with_bounded_attempts() -> None:
    session, ws, grok = _session()
    grok._raises = [GrokConnectionError("dropped")]
    task = asyncio.create_task(session._grok_loop())
    await asyncio.wait_for(task, timeout=5)
    assert grok.reconnects == 1
    assert "session.recovering" in ws.types()
    assert "session.restored" in ws.types()
