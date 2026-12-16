"""Segment-engine WebSocket bridge routing (same transport as the legacy hub)."""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.realtime.segment_session import SegmentLessonSession


class ScriptedWebSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.accepted = False
        self.closed: int | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> dict:
        item = await self.incoming.get()
        if item is None:
            raise WebSocketDisconnect()
        return item

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = code

    def push_text(self, payload: dict) -> None:
        self.incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(payload)})

    def push_disconnect(self) -> None:
        self.incoming.put_nowait(None)


class FakeOrchestrator:
    def __init__(self) -> None:
        self.acks = []
        self.cancelled: list[str] = []
        self.interrupts: list[dict] = []
        self.resumes = 0
        self.paused: list[str] = []
        self.interruption_stack: list = []

    def handle_board_ack(self, ack) -> bool:
        self.acks.append(ack)
        return True

    async def cancel_active_speech(self, reason: str = "barge_in"):
        self.cancelled.append(reason)
        return "utt_1"

    async def interrupt(self, **kwargs):
        self.interrupts.append(kwargs)
        return object()

    async def resume(self) -> None:
        self.resumes += 1

    async def pause(self, reason: str = "student") -> None:
        self.paused.append(reason)


def _settings(**overrides) -> Settings:
    values = {
        "database_url": "sqlite+aiosqlite:///./unit.db",
        "teaching_api_key": "test-key",
        "speech_provider": "mock",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.mark.asyncio
async def test_socket_sends_session_ready_and_pong(client, seeded_student, make_lesson, monkeypatch):
    lesson = await make_lesson(seeded_student)
    websocket = ScriptedWebSocket()

    async def _noop_start(self) -> None:
        return None

    monkeypatch.setattr(SegmentLessonSession, "_start_teaching", _noop_start)
    session = SegmentLessonSession(websocket, lesson["id"], _settings())
    websocket.push_text({"type": "ping", "t": 42})
    websocket.push_disconnect()

    await asyncio.wait_for(session.run(seeded_student["token"]), timeout=10)

    assert websocket.accepted
    ready = next(message for message in websocket.sent if message["type"] == "session.ready")
    assert ready["lesson_id"] == lesson["id"]
    assert ready["teaching"]["engine"] == "segment"
    assert ready["audio"]["turn_detection"] == "segment_asr"
    assert any(message["type"] == "pong" and message["t"] == 42 for message in websocket.sent)


@pytest.mark.asyncio
async def test_message_routing_to_orchestrator():
    websocket = ScriptedWebSocket()
    session = SegmentLessonSession(websocket, "lesson_1", _settings())
    fake = FakeOrchestrator()
    session.orchestrator = fake  # type: ignore[assignment]

    await session._handle_message(
        {
            "type": "board.operation.ack",
            "operation_id": "op_1",
            "event_id": "evt_1",
            "sequence": 3,
            "status": "rendered",
        }
    )
    assert fake.acks and fake.acks[0].operation_id == "op_1"

    await session._handle_message({"type": "audio.start", "reason": "listen"})
    assert fake.cancelled == [], "passive listening must not stop the tutor"

    await session._handle_message({"type": "audio.start", "reason": "barge_in"})
    assert fake.cancelled == ["barge_in"]
    assert websocket.sent[-1]["type"] == "teacher.state"

    session._capturing = True
    await session._on_audio(b"\x00\x01" * 100)
    await session._handle_message({"type": "audio.stop", "submitted": True})
    assert fake.interrupts and len(fake.interrupts[0]["audio"]) == 200

    await session._handle_message({"type": "session.interrupt"})
    assert fake.cancelled[-1] == "client_interrupt"

    count = len(websocket.sent)
    await session._handle_message({"type": "not_a_real_message"})
    assert websocket.sent[count]["type"] == "error"
    assert websocket.sent[count]["code"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_speech_lifecycle_is_mirrored_to_playback_messages():
    websocket = ScriptedWebSocket()
    session = SegmentLessonSession(websocket, "lesson_1", _settings())
    await session.publish_teaching_event(
        "lesson_1",
        {"event_type": "speech.completed", "payload": {"utterance_id": "utt_1"}},
    )
    assert [message["type"] for message in websocket.sent] == [
        "speech.completed",
        "audio.done",
        "teacher.state",
    ]
    websocket.sent.clear()
    await session.publish_teaching_event(
        "lesson_1",
        {
            "event_type": "speech.cancelled",
            "payload": {"utterance_id": "utt_1", "reason": "interrupted"},
        },
    )
    assert websocket.sent[1] == {
        "type": "audio.truncated",
        "response_id": "utt_1",
        "reason": "interrupted",
    }


@pytest.mark.asyncio
async def test_shutdown_accumulates_total_lesson_duration(
    client, seeded_student, make_lesson
):
    import time

    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(seeded_student)
    session = SegmentLessonSession(ScriptedWebSocket(), lesson["id"], _settings())
    session._connected_at = time.monotonic() - 2.0
    await session._shutdown()
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert int(row.live_seconds or 0) >= 2


@pytest.mark.asyncio
async def test_mic_audio_is_capped():
    websocket = ScriptedWebSocket()
    session = SegmentLessonSession(websocket, "lesson_1", _settings())
    session._capturing = True
    from app.realtime.segment_session import MAX_STUDENT_AUDIO_BYTES

    await session._on_audio(b"\x00\x00" * (MAX_STUDENT_AUDIO_BYTES // 2))
    await session._on_audio(b"\x00\x00")
    assert session._capturing is False
    assert len(session._audio) == MAX_STUDENT_AUDIO_BYTES
    assert websocket.sent[-1]["code"] == "invalid_arguments"
