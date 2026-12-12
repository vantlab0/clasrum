"""Semantic VAD integration: provider turn completion + PTT fallback.

With ``qwen_turn_detection=semantic_vad`` (the default) Qwen detects student
speech end, commits the buffer, and auto-creates the reply. The hub must
consume that turn exactly once (late commit acks / audio.stop are no-ops, not
empty-answer discards that re-open waiting_for_student), close capture on
speech_stopped, and keep the manual push-to-talk commit path working when
the release wins the race. In manual mode none of the VAD consumption may
fire.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import app.realtime.hub as hub_module
from app.realtime.hub import (
    CLIENT_AUDIO_START,
    CLIENT_AUDIO_STOP,
    MSG_MIC_LOCK,
    LessonRealtimeHub,
    LessonSocket,
)


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    def of_type(self, msg_type: str) -> list[dict]:
        return [m for m in self.sent if m.get("type") == msg_type]


class FakeQwen:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.create_response_count = 0
        self.commit_count = 0
        self.clear_audio_count = 0
        self.prompt_texts: list[str] = []

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        return None

    async def append_audio(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        self.commit_count += 1

    async def clear_audio(self) -> None:
        self.clear_audio_count += 1

    async def create_response(self) -> None:
        self.create_response_count += 1

    async def cancel_response(self) -> None:
        return None

    async def function_call_output(
        self, call_id: str, output: str, *, continue_response: bool = False
    ) -> None:
        return None

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)

    async def iterate(self):
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        await self.queue.put(None)

    def push(self, event: dict) -> None:
        self.queue.put_nowait(event)


def _socket(qwen: FakeQwen) -> LessonSocket:
    return LessonSocket(
        websocket=FakeWs(),
        lesson_id="lesson-1",
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,  # type: ignore[arg-type]
        startup_has_board_event=True,
        startup_has_visual_event=True,
        turn_detection_server_vad=True,
    )


@pytest.mark.asyncio
async def test_speech_stopped_closes_capture_for_provider_turn() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.waiting_for_student = True
    socket.active_student_turn_id = "student_turn_3"
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_stopped"})
    for _ in range(200):
        if socket.vad_turn_id == "student_turn_3":
            break
        await asyncio.sleep(0.01)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert socket.vad_turn_id == "student_turn_3"
    assert socket.mic_unlocked is False
    assert socket.audio_turn_active is False
    assert socket.waiting_for_student is False
    assert any(m.get("type") == MSG_MIC_LOCK for m in socket.websocket.sent)


@pytest.mark.asyncio
async def test_speech_stopped_ignored_in_manual_mode(monkeypatch) -> None:
    """Push-to-talk fallback retained: with manual turn detection the
    provider never ends the turn; local release/audio.stop owns completion."""
    monkeypatch.setattr(
        hub_module,
        "get_settings",
        lambda: SimpleNamespace(qwen_turn_detection="manual", qwen_vad_silence_ms=900),
    )
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.turn_detection_server_vad = False
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.waiting_for_student = True
    socket.active_student_turn_id = "student_turn_1"
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_stopped"})
    await asyncio.sleep(0.1)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert socket.audio_turn_active is True, "manual mode: capture stays open until release"
    assert socket.vad_turn_id is None
    assert not socket.websocket.of_type(MSG_MIC_LOCK)


@pytest.mark.asyncio
async def test_vad_auto_response_consumes_pending_commit_once() -> None:
    """A provider-created reply (no hub request) for a committed student turn
    is consumed once; the later manual commit ack must not create a second
    response or prompt."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.active_student_turn_id = "student_turn_7"
    socket.pending_commit_turn_id = "student_turn_7"
    socket.pending_commit_request_id = "req_7"
    socket.waiting_for_student = False
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r_vad"}})
    for _ in range(200):
        if socket.vad_response_for_turn_id == "student_turn_7":
            break
        await asyncio.sleep(0.01)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert socket.vad_response_for_turn_id == "student_turn_7"
    assert "student_turn_7" in socket.committed_turn_ids
    assert socket.pending_commit_turn_id is None
    assert socket.waiting_for_student is False
    # Late manual-commit acknowledgement: ignored, no duplicate response.
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 0
    assert qwen.prompt_texts == []


@pytest.mark.asyncio
async def test_audio_stop_after_vad_consumption_does_not_reopen_wait() -> None:
    """Regression: appended chunks reset to 0 when the VAD response starts;
    a late submitted audio.stop used to hit the empty-turn path and set
    waiting_for_student=True, stalling the lesson after the VAD reply."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.active_student_turn_id = "student_turn_9"
    socket.vad_response_for_turn_id = "student_turn_9"
    socket.audio_appended_chunks = 0
    socket.waiting_for_student = False
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "req_9",
        }),
    )
    assert socket.waiting_for_student is False
    assert socket.vad_response_for_turn_id is None
    assert qwen.commit_count == 0, "VAD-consumed turn must not be committed again"


@pytest.mark.asyncio
async def test_vad_turn_watchdog_commits_when_provider_stays_silent(monkeypatch) -> None:
    """If speech_stopped never leads to a provider auto-response, the hub
    commits the buffered turn itself exactly once (pending-commit path)."""
    monkeypatch.setattr(hub_module, "VAD_TURN_WATCHDOG_SECONDS", 0.3)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.waiting_for_student = True
    socket.student_turn_origin = "answer"
    socket.active_student_turn_id = "student_turn_5"
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_stopped"})
    for _ in range(300):
        if qwen.commit_count >= 1:
            break
        await asyncio.sleep(0.01)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert qwen.commit_count == 1, "watchdog must commit the VAD-ended turn once"
    assert socket.pending_commit_turn_id == "student_turn_5"
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_manual_ptt_commit_still_works_under_semantic_vad(monkeypatch) -> None:
    """Fallback path: in VAD mode the hub does NOT commit on release (docs:
    the provider auto-commits); a short watchdog commits exactly once only
    if no provider auto-commit/response arrives (commit_audio -> committed
    ack -> exactly one prompted response)."""
    monkeypatch.setattr(hub_module, "VAD_FALLBACK_COMMIT_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    # Open an answer window the way wait_for_student would.
    socket.mic_unlocked = True
    socket.mic_request_id = "req_1"
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "req_1",
        }),
    )
    socket.audio_appended_chunks = 2
    socket.audio_turn_active = True
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "req_1",
        }),
    )
    # No immediate manual commit in VAD mode; fallback fires after grace.
    assert qwen.commit_count == 0
    assert socket.pending_commit_turn_id
    for _ in range(100):
        if qwen.commit_count >= 1:
            break
        await asyncio.sleep(0.01)
    assert qwen.commit_count == 1
    assert socket.pending_commit_turn_id
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 1
    assert socket.active_student_turn_id in socket.committed_turn_ids
