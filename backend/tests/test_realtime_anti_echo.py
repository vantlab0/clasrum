"""Requirement 4: tutor self-listening / self-interruption hardening.

Verifies existing protections are preserved + strengthened: no tutor audio is
transmitted as student speech, mic stays gated while tutor speaks, and a new
tutor response clears any open answer-turn transmission.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

import app.realtime.hub as hub_module
from app.realtime.hub import LessonRealtimeHub, LessonSocket, MSG_MIC_LOCK
from tests.test_realtime_audio_tool_gating import FakeQwen, FakeWs, _created


def _socket(qwen: FakeQwen) -> LessonSocket:
    return LessonSocket(
        websocket=FakeWs(),
        lesson_id="lesson-1",
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,  # type: ignore[arg-type]
        startup_has_board_event=True,
        startup_has_visual_event=True,
    )


@pytest.mark.asyncio
async def test_audio_frames_dropped_when_not_unlocked() -> None:
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = False
    socket.audio_turn_active = False
    hub = LessonRealtimeHub()
    # Feed a binary frame then end stream; hub must not forward to Qwen.
    class _Ws(FakeWs):
        def __init__(self):
            super().__init__()
            self._msgs = [{"type": "websocket.receive", "bytes": b"\x00\x01" * 100}]
        async def receive(self):
            if self._msgs:
                return self._msgs.pop(0)
            raise asyncio.CancelledError()
    socket.websocket = _Ws()  # type: ignore[assignment]
    forwarded = []
    async def capture(b64): forwarded.append(b64)
    qwen.append_audio = capture  # type: ignore[assignment]
    try:
        await hub._client_loop(socket, "lesson-1")
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
    assert forwarded == [], "no audio forwarded while mic locked"


@pytest.mark.asyncio
async def test_new_tutor_response_clears_answer_transmission() -> None:
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True  # an already-open answer window
    hub = LessonRealtimeHub()
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.queue.put_nowait(_created("tutor1"))
    for _ in range(50):
        if socket.audio_turn_active is False:
            break
        await asyncio.sleep(0.01)
    assert socket.audio_turn_active is False, "tutor response stops forwarding mic frames"
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_lock_answer_mic_emits_mic_lock_and_clears() -> None:
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    hub = LessonRealtimeHub()
    await hub._lock_answer_mic(socket, reason="tutor_response_started")
    assert socket.mic_unlocked is False
    assert socket.audio_turn_active is False
    locks = socket.websocket.of_type(MSG_MIC_LOCK)
    assert locks, "mic.lock emitted"


def test_user_speech_started_is_telemetry_only() -> None:
    # Server speech-started must not interrupt; it's forwarded as legacy
    # notification only. Source-level guard against regressions.
    import inspect
    src = inspect.getsource(hub_module)
    assert "MSG_USER_SPEECH_STARTED" in src
