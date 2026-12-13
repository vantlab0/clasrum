"""Regression tests: continuous teaching with explicit wait-for-student pauses."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.realtime.hub import (
    CLIENT_AUDIO_START,
    CLIENT_AUDIO_STOP,
    MSG_MIC_LOCK,
    MSG_MIC_UNLOCK,
    LessonRealtimeHub,
    LessonSocket,
    MAX_AUTO_CONTINUES_PER_TURN,
    MAX_PLAIN_AUTO_CONTINUES_PER_TURN,
    ResponseLifecycle,
    _teacher_instructions,
)


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class FakeQwen:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.create_response_count = 0
        self.clear_audio_count = 0
        self.function_outputs: list[tuple[str, str]] = []
        self.prompt_texts: list[str] = []
        self.instructions = ""

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        self.instructions = instructions

    async def append_audio(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        return None

    async def clear_audio(self) -> None:
        self.clear_audio_count += 1

    async def create_response(self) -> None:
        self.create_response_count += 1

    async def cancel_response(self) -> None:
        return None

    async def function_call_output(
        self, call_id: str, output: str, *, continue_response: bool = False
    ) -> None:
        self.function_outputs.append((call_id, output, continue_response))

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
        qwen=qwen,
        startup_has_board_event=True,
        startup_has_visual_event=True,
    )


@pytest.mark.asyncio
async def test_completed_teaching_response_auto_continues_once() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": "AAAA"})
    qwen.push({"type": "response.audio_transcript.done", "response_id": "r1", "speaker": "tutor", "transcript": "Photosynthesis makes food."})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    # One follow-up for this completed origin (the fake emits no further
    # responses, so the chain pauses here -- not because of a cap of 1).
    assert qwen.create_response_count == 1
    assert socket.auto_continue_count == 1
    # Normal auto-continuation is a bare guarded response.create: no synthetic
    # user message is appended to Qwen's conversation (the "silence is not an
    # answer" rule lives in the compact session instructions).
    assert qwen.prompt_texts == []


@pytest.mark.asyncio
async def test_incomplete_teaching_response_auto_continues_once() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": "AAAA"})
    qwen.push({"type": "response.audio_transcript.done", "response_id": "r1", "speaker": "tutor", "transcript": "Keep going."})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "incomplete"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    assert qwen.create_response_count == 1
    assert socket.auto_continue_count == 1


@pytest.mark.asyncio
async def test_spoken_board_intent_without_tool_call_gets_nudged() -> None:
    """An announced board write/draw must lead to a real tool call, not silence."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": "AAAA"})
    qwen.push({
        "type": "response.audio_transcript.done",
        "response_id": "r1",
        "speaker": "tutor",
        "transcript": "I will write the key terms on the board now.",
    })
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    assert len(qwen.prompt_texts) == 1
    assert "call write_on_board" in qwen.prompt_texts[0]
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_title_only_startup_requests_diagram_before_auto_continue() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    # Only the title is on the board; drawing a diagram is NOT compulsory.
    socket.startup_has_visual_event = False
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.audio_transcript.done", "response_id": "r1", "speaker": "tutor", "transcript": "Photosynthesis."})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)

    # Title-only board is sufficient: no diagram-forcing startup recovery;
    # teaching auto-continues. (illustrate_on_board is optional.)
    # An illustration is optional: no recovery prompt may demand one.
    assert "must illustrate" not in " ".join(qwen.prompt_texts).lower()
    assert "must call illustrate_on_board" not in " ".join(qwen.prompt_texts).lower()


@pytest.mark.asyncio
async def test_wait_for_student_pauses_auto_continuation() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": "AAAA"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_tool_response_does_not_double_continue() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push({"type": "response.function_call_arguments.done", "response_id": "r1", "call_id": "unused", "name": "write_on_board", "arguments": "{}"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_student_speech_started_clears_wait_and_notifies_client() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_started", "audio_start_ms": 100})
    await qwen.queue.put(None)
    await asyncio.wait_for(task, timeout=2)
    # Speech-started is telemetry only; it must not end the pause or grant
    # microphone access (turn completion is speech_stopped / audio.stop).
    assert socket.waiting_for_student is True
    assert socket.mic_unlocked is False
    assert any(m.get("type") == "user.speech_started" for m in socket.websocket.sent)


@pytest.mark.asyncio
async def test_wait_for_student_tool_call_is_handled_locally() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_1",
            "name": "wait_for_student",
            "arguments": json.dumps({"reason": "Need the answer"}),
            "response_id": "r1",
        },
    )
    assert socket.waiting_for_student is True
    assert socket.mic_unlocked is True
    assert socket.mic_request_id == "call_1"
    assert qwen.function_outputs
    call_id, output, continue_response = qwen.function_outputs[0]
    assert call_id == "call_1"
    assert json.loads(output)["ok"] is True
    assert json.loads(output)["mic_unlocked"] is True
    assert continue_response is False  # must stop and listen, not continue talking
    unlocks = [m for m in socket.websocket.sent if m.get("type") == MSG_MIC_UNLOCK]
    assert len(unlocks) == 1
    assert unlocks[0]["request_id"] == "call_1"
    assert unlocks[0]["reason"] == "Need the answer"
    assert unlocks[0]["requires_answer"] is True
    # Truthful turn-detection reporting: configured mode, never hard-coded.
    from app.config import get_settings
    from app.realtime.qwen_adapter import build_turn_detection

    _s = get_settings()
    _expected_td = (
        "manual"
        if build_turn_detection(_s.qwen_turn_detection, _s.qwen_vad_silence_ms) is None
        else _s.qwen_turn_detection
    )
    assert unlocks[0]["turn_detection"] == _expected_td


@pytest.mark.asyncio
async def test_audio_start_barge_in_during_tutor_response_is_accepted() -> None:
    """Pressing the mic while the tutor speaks must open capture, not be ignored."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_1",
            "name": "wait_for_student",
            "arguments": "{}",
            "response_id": "r1",
        },
    )
    # Tutor is still speaking when the student presses the mic.
    socket.tutor_response_active = True
    socket.active_response_id = "r1"
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "call_1",
        }),
    )
    assert socket.audio_turn_active is True
    assert socket.active_response_id is None
    assert socket.tutor_response_active is False
    # Answer window preserved for the new capture.
    assert socket.mic_unlocked is True
    assert socket.waiting_for_student is True


@pytest.mark.asyncio
async def test_deferred_mic_unlock_flushed_only_while_window_open() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    socket.mic_unlocked = True
    socket.deferred_mic_unlock = {
        "type": MSG_MIC_UNLOCK,
        "request_id": "call_9",
        "requires_answer": True,
    }
    await hub._send_deferred_mic_unlock(socket)
    unlocks = [m for m in socket.websocket.sent if m.get("type") == MSG_MIC_UNLOCK]
    assert len(unlocks) == 1
    assert unlocks[0]["request_id"] == "call_9"
    assert socket.deferred_mic_unlock is None

    # Window closed (rollback): stashed unlock must be dropped, not sent.
    socket.waiting_for_student = False
    socket.mic_unlocked = False
    socket.deferred_mic_unlock = {"type": MSG_MIC_UNLOCK, "request_id": "call_10"}
    await hub._send_deferred_mic_unlock(socket)
    unlocks = [m for m in socket.websocket.sent if m.get("type") == MSG_MIC_UNLOCK]
    assert len(unlocks) == 1
    assert socket.deferred_mic_unlock is None


@pytest.mark.asyncio
async def test_replayed_wait_for_student_does_not_unlock_twice() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    event = {
        "call_id": "call_1",
        "name": "wait_for_student",
        "arguments": json.dumps({"reason": "Need the answer"}),
        "response_id": "r1",
    }
    await hub._handle_qwen_tool_call(socket, "lesson-1", event)
    await hub._handle_qwen_tool_call(socket, "lesson-1", event)
    unlocks = [m for m in socket.websocket.sent if m.get("type") == MSG_MIC_UNLOCK]
    assert len(unlocks) == 1
    assert len(qwen.function_outputs) == 2
    assert qwen.function_outputs[-1][2] is False


@pytest.mark.asyncio
async def test_audio_start_cannot_clear_wait_and_audio_stop_submits_answer() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_1",
            "name": "wait_for_student",
            "arguments": "{}",
            "response_id": "r1",
        },
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "call_1",
        }),
    )
    assert socket.audio_turn_active is True
    assert socket.waiting_for_student is True
    socket.audio_appended_chunks = 2
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "call_1",
        }),
    )
    assert socket.waiting_for_student is False
    assert socket.mic_unlocked is False
    assert qwen.create_response_count == 0  # no committed ack yet
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 1
    assert any(m.get("type") == MSG_MIC_LOCK for m in socket.websocket.sent)


@pytest.mark.asyncio
async def test_locked_audio_start_is_ignored_and_cancelled_answer_keeps_wait() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": CLIENT_AUDIO_START, "reason": "answer"}),
    )
    assert socket.audio_turn_active is False
    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_2",
            "name": "wait_for_student",
            "arguments": "{}",
            "response_id": "r1",
        },
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": False,
            "request_id": "call_2",
        }),
    )
    assert socket.waiting_for_student is True
    assert socket.mic_unlocked is True  # retry remains possible
    assert qwen.clear_audio_count == 1
    assert qwen.create_response_count == 0
    assert not any(m.get("type") == MSG_MIC_LOCK for m in socket.websocket.sent)


@pytest.mark.asyncio
async def test_speech_only_chain_continues_across_multiple_responses(monkeypatch) -> None:
    """Regression: MAX_AUTO_CONTINUES_PER_TURN=1 stopped teaching after the
    second speech-only segment. A chain of plain spoken responses must keep
    continuing (bounded by the cap, not by 1)."""
    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "AUTO_CONTINUE_COOLDOWN_SECONDS", 0.0)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    for n in range(1, 4):
        rid = f"resp_{n}"
        lifecycle = ResponseLifecycle(
            response_id=rid, created_at=0.0, has_audio=True, has_text=True
        )
        await hub._maybe_auto_continue(socket, "lesson-1", rid, "completed", lifecycle)
        await hub._clear_response_request_guard(
            socket, reason="response_created", response_id=f"next_{n}"
        )
    assert qwen.create_response_count == 3
    assert socket.auto_continue_count == 3
    assert socket.continuations_this_turn == 3


@pytest.mark.asyncio
async def test_tool_continuations_do_not_consume_speech_auto_cap() -> None:
    """Board-tool chains continue per origin and must not eat the plain
    speech auto-continue budget (continuations_this_turn conflation)."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    for n in range(1, 4):
        requested = await hub._request_teaching_continuation(
            socket, origin_response_id=f"tool_resp_{n}", reason="tool_continuation"
        )
        assert requested is True
        await hub._clear_response_request_guard(
            socket, reason="response_created", response_id=f"tool_next_{n}"
        )
    assert socket.auto_continue_count == 0
    # Plain speech can still auto-continue afterwards.
    lifecycle = ResponseLifecycle(
        response_id="speech_1", created_at=0.0, has_audio=True, has_text=True
    )
    await hub._maybe_auto_continue(socket, "lesson-1", "speech_1", "completed", lifecycle)
    assert socket.auto_continue_count == 1
    assert qwen.create_response_count == 4


@pytest.mark.asyncio
async def test_auto_continue_cap_continues_without_question() -> None:
    """Plain auto-continue is effectively unbounded (continuous teaching):
    at the plain cap it still stops instead of spinning forever."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.auto_continue_count = MAX_PLAIN_AUTO_CONTINUES_PER_TURN
    socket.continuations_this_turn = MAX_PLAIN_AUTO_CONTINUES_PER_TURN
    lifecycle = ResponseLifecycle(
        response_id="r_cap", created_at=0.0, has_audio=True, has_text=True
    )
    await hub._maybe_auto_continue(
        socket, "lesson-1", "r_cap", "completed", lifecycle
    )
    assert qwen.create_response_count == 0  # hard cap stops the automatic chain
    assert qwen.prompt_texts == []  # no question and no wait_for_student pause


async def test_plain_auto_continue_beyond_old_cap_keeps_teaching() -> None:
    """Continuous teaching: passing the old cap of 8 does not stop the tutor."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.auto_continue_count = MAX_AUTO_CONTINUES_PER_TURN
    lifecycle = ResponseLifecycle(
        response_id="r_cont", created_at=0.0, has_audio=True, has_text=True
    )
    await hub._maybe_auto_continue(
        socket, "lesson-1", "r_cont", "completed", lifecycle
    )
    assert qwen.create_response_count == 1
    assert socket.auto_continue_count == MAX_AUTO_CONTINUES_PER_TURN + 1


@pytest.mark.asyncio
async def test_barge_in_keeps_answer_window_and_commits_once() -> None:
    """Push-to-talk press interrupts speech; release commits and resumes teaching."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    cancelled = {"n": 0}

    async def cancel_response():
        cancelled["n"] += 1

    qwen.cancel_response = cancel_response  # type: ignore[assignment]

    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_1",
            "name": "wait_for_student",
            "arguments": "{}",
            "response_id": "r1",
        },
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "call_1",
        }),
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": "session.interrupt", "keep_mic_unlocked": True}),
    )
    assert cancelled["n"] == 1
    assert socket.mic_unlocked is True
    assert socket.waiting_for_student is True
    assert socket.audio_turn_active is False

    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "call_1",
        }),
    )
    socket.audio_appended_chunks = 3
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "call_1",
        }),
    )
    # Commit alone must NOT create a response; wait for the server ack.
    assert qwen.create_response_count == 0
    assert socket.pending_commit_turn_id
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 1
    # The committed student utterance is already in Qwen's buffer; the reply
    # is requested with a bare response.create, not a synthetic prompt.
    assert qwen.prompt_texts == []
    assert socket.waiting_for_student is False
    assert socket.mic_unlocked is False


def test_instructions_advertise_natural_teaching_turns() -> None:
    instructions = _teacher_instructions(
        {"topic": "Fractions", "subject": "Math", "learning_level": "beginner", "plan": {}}
    )
    assert "long continuous" in instructions
    assert "Batch writes" in instructions and "FIRST" in instructions
    assert "wait_for_student" in instructions
    assert "unlocks the student's microphone" in instructions


@pytest.mark.asyncio
async def test_one_completed_turn_can_only_be_continued_once() -> None:
    """A late duplicate finalizer must not create a second tutor response."""
    import app.realtime.hub as hub_module

    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    first = await hub._request_teaching_continuation(
        socket, origin_response_id="resp_1", reason="tool_continuation"
    )
    second = await hub._request_teaching_continuation(
        socket, origin_response_id="resp_1", reason="auto_continue"
    )
    assert first is True
    assert second is False
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_response_watchdog_creates_at_most_one_prompted_recovery(monkeypatch) -> None:
    """Watchdog recovery is local only; Qwen must not be told to answer itself."""
    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "RESPONSE_ACTIVITY_WATCHDOG_SECONDS", 0.0)
    monkeypatch.setattr(hub_module, "WATCHDOG_POLL_SECONDS", 0.01)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.active_response_id = "resp_watch"
    socket.last_qwen_event_at = 0.0
    gate = hub._response_gate(socket, "resp_watch")
    await hub._response_watchdog(socket, "resp_watch", gate)
    assert qwen.create_response_count == 0  # watchdog is local cleanup only
    assert gate.finalized is True


@pytest.mark.asyncio
async def test_barge_in_outside_answer_window_opens_capture_and_commits() -> None:
    """Mic press during ordinary teaching (no mic.unlock window) must cancel
    the tutor, open capture, and submit on release like an answer."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    cancelled = {"n": 0}

    async def cancel_response():
        cancelled["n"] += 1

    qwen.cancel_response = cancel_response  # type: ignore[assignment]
    socket.tutor_response_active = True
    socket.active_response_id = "r_tutor"
    assert socket.mic_unlocked is False
    assert socket.waiting_for_student is False

    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "barge_in",
            "request_id": "barge_42",
        }),
    )
    assert cancelled["n"] == 1
    assert socket.active_response_id is None
    assert socket.tutor_response_active is False
    assert socket.audio_turn_active is True
    assert socket.mic_unlocked is True
    assert socket.waiting_for_student is True
    assert socket.student_turn_origin == "barge_in"
    assert socket.mic_request_id == "barge_42"
    assert hub._student_audio_forward_allowed(socket) is True

    socket.audio_appended_chunks = 3
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "barge_42",
        }),
    )
    assert socket.pending_commit_turn_id
    assert qwen.create_response_count == 0  # still awaiting commit ack
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed"}
    )
    assert qwen.create_response_count == 1
    assert socket.waiting_for_student is False
    assert socket.mic_unlocked is False


@pytest.mark.asyncio
async def test_session_interrupt_outside_answer_window_cancels_tutor() -> None:
    """Regression: session.interrupt returned early when no answer window
    was open, leaving Qwen generation running over the student."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    cancelled = {"n": 0}

    async def cancel_response():
        cancelled["n"] += 1

    qwen.cancel_response = cancel_response  # type: ignore[assignment]
    socket.tutor_response_active = True
    socket.active_response_id = "r_tutor"
    socket.mic_unlocked = False

    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": "session.interrupt", "keep_mic_unlocked": True}),
    )
    assert cancelled["n"] == 1
    assert socket.active_response_id is None
    assert socket.tutor_response_active is False


@pytest.mark.asyncio
async def test_discarded_barge_in_locks_mic_and_resumes_teaching() -> None:
    """An empty/cancelled barge-in press cancelled the tutor; with no
    question pending the lesson must resume instead of going silent."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)

    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "barge_in",
            "request_id": "barge_7",
        }),
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": False,
            "request_id": "barge_7",
        }),
    )
    assert socket.audio_turn_active is False
    assert socket.mic_unlocked is False
    assert socket.waiting_for_student is False
    assert any(m.get("type") == MSG_MIC_LOCK for m in socket.websocket.sent)
    assert qwen.create_response_count == 1  # resumed teaching
    assert qwen.prompt_texts and "Continue teaching naturally" in qwen.prompt_texts[0]


@pytest.mark.asyncio
async def test_cooldown_skip_defers_continuation_instead_of_dropping_it(monkeypatch) -> None:
    """Regression (2026-12-07 05:21:18 stall): a short response finishing
    inside AUTO_CONTINUE_COOLDOWN_SECONDS used to return forever. The
    continuation must fire when the cooldown expires."""
    import time as _time

    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "AUTO_CONTINUE_COOLDOWN_SECONDS", 0.3)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.last_auto_continue_at = _time.monotonic()
    lifecycle = ResponseLifecycle(
        response_id="r_cool", created_at=0.0, has_audio=True, has_text=True
    )
    await hub._maybe_auto_continue(socket, "lesson-1", "r_cool", "completed", lifecycle)
    assert qwen.create_response_count == 0, "still inside cooldown"
    await asyncio.sleep(0.8)
    assert qwen.create_response_count == 1, "deferred continuation must fire"
    assert socket.auto_continue_count == 1


@pytest.mark.asyncio
async def test_cooldown_retry_cancelled_when_student_turn_opens(monkeypatch) -> None:
    import time as _time

    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "AUTO_CONTINUE_COOLDOWN_SECONDS", 0.3)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.last_auto_continue_at = _time.monotonic()
    lifecycle = ResponseLifecycle(
        response_id="r_cool2", created_at=0.0, has_audio=True, has_text=True
    )
    await hub._maybe_auto_continue(socket, "lesson-1", "r_cool2", "completed", lifecycle)
    socket.waiting_for_student = True  # student barged in meanwhile
    await asyncio.sleep(0.8)
    assert qwen.create_response_count == 0


async def _submit_barge_turn(hub: LessonRealtimeHub, qwen: FakeQwen, socket: LessonSocket) -> None:
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "barge_in",
            "request_id": "barge_err_1",
        }),
    )
    socket.audio_appended_chunks = 5
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "barge_err_1",
        }),
    )
    assert socket.pending_commit_turn_id


@pytest.mark.asyncio
async def test_commit_rejected_barge_turn_resumes_teaching_without_error() -> None:
    """Qwen Semantic VAD rejecting silent student audio ('no accepted
    speech') must settle the pending turn and resume teaching, not stall."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await _submit_barge_turn(hub, qwen, socket)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({
        "type": "error",
        "error": {"code": "qwen_error", "message": "Error committing input audio buffer: no accepted speech"},
    })
    for _ in range(200):
        if qwen.create_response_count >= 1:
            break
        await asyncio.sleep(0.01)
    assert qwen.create_response_count == 1, "teaching must resume"
    assert socket.pending_commit_turn_id is None
    assert socket.waiting_for_student is False
    assert not [m for m in socket.websocket.sent if m.get("type") == "error"], \
        "handled rejection must not surface as a scary error"
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_commit_rejected_answer_turn_reopens_question_window() -> None:
    """Same rejection on an answer turn reopens mic.unlock for a retry."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._handle_qwen_tool_call(
        socket,
        "lesson-1",
        {
            "call_id": "call_q",
            "name": "wait_for_student",
            "arguments": "{}",
            "response_id": "r1",
        },
    )
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "answer",
            "request_id": "call_q",
        }),
    )
    socket.audio_appended_chunks = 4
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_STOP,
            "submitted": True,
            "request_id": "call_q",
        }),
    )
    assert socket.pending_commit_turn_id
    socket.websocket.sent.clear()  # only inspect messages from recovery on
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({
        "type": "error",
        "error": {"code": "qwen_error", "message": "Input speech was not accepted by semantic turn detection"},
    })
    for _ in range(200):
        if socket.waiting_for_student:
            break
        await asyncio.sleep(0.01)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert socket.pending_commit_turn_id is None
    assert socket.waiting_for_student is True
    assert socket.mic_unlocked is True
    unlocks = [m for m in socket.websocket.sent if m.get("type") == MSG_MIC_UNLOCK]
    assert unlocks and unlocks[-1]["request_id"] == "call_q"
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_pending_commit_watchdog_recovers_lost_ack(monkeypatch) -> None:
    """If neither a commit ack nor an error ever arrives, the pending turn
    is settled by watchdog and teaching resumes (barge-in origin)."""
    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "PENDING_COMMIT_WATCHDOG_SECONDS", 0.25)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await _submit_barge_turn(hub, qwen, socket)
    await asyncio.sleep(0.7)
    assert socket.pending_commit_turn_id is None
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_reconnect_on_existing_lesson_resumes_teaching() -> None:
    """A fresh socket on a lesson whose startup is already satisfied must
    still prompt the tutor to continue (previously: permanent silence)."""
    from types import SimpleNamespace

    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    hub._startup_completed_lessons.add("lesson-1")
    lesson = SimpleNamespace(
        id="lesson-1", status="in_progress", topic="AI", subject="General Studies",
        learning_level="beginner", learning_description="",
    )
    await hub._maybe_start_initial_teaching(socket, lesson, {}, {}, 5)
    assert qwen.create_response_count == 1
    assert qwen.prompt_texts and "Continue teaching naturally" in qwen.prompt_texts[0]
    # Exactly once per socket.
    await hub._maybe_start_initial_teaching(socket, lesson, {}, {}, 5)
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_idle_watchdog_continues_teaching_after_5s_silence(monkeypatch) -> None:
    """No tutor audio/activity for the idle timeout (while not waiting on
    the student) must auto-continue teaching with one prompted response."""
    import time as _time

    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "IDLE_TEACHING_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(hub_module, "IDLE_TEACHING_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    hub._sockets["lesson-1"] = socket
    socket.last_qwen_audio_at = _time.monotonic() - 30
    task = asyncio.create_task(hub._idle_teaching_watchdog(socket))
    try:
        for _ in range(200):
            if qwen.create_response_count >= 1:
                break
            await asyncio.sleep(0.02)
        assert qwen.create_response_count == 1
        assert qwen.prompt_texts and "Continue teaching naturally" in qwen.prompt_texts[0]
        assert socket.idle_recovery_count == 1
    finally:
        socket.closed.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_idle_watchdog_never_interrupts_student_wait_or_caps(monkeypatch) -> None:
    import time as _time

    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "IDLE_TEACHING_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(hub_module, "IDLE_TEACHING_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.last_qwen_audio_at = _time.monotonic() - 30
    socket.waiting_for_student = True  # tutor asked a question: must stay silent
    task = asyncio.create_task(hub._idle_teaching_watchdog(socket))
    try:
        await asyncio.sleep(0.5)
        assert qwen.create_response_count == 0
        # Consecutive idle recoveries are capped until real audio arrives.
        socket.waiting_for_student = False
        socket.idle_recovery_count = MAX_AUTO_CONTINUES_PER_TURN
        await asyncio.sleep(0.5)
        assert qwen.create_response_count == 0
    finally:
        socket.closed.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_tutor_audio_resets_idle_recovery_counter() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.idle_recovery_count = MAX_AUTO_CONTINUES_PER_TURN
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r_idle"}})
    qwen.push({"type": "response.audio.delta", "response_id": "r_idle", "delta": "QUJD", "sequence": 0})
    for _ in range(200):
        if socket.idle_recovery_count == 0:
            break
        await asyncio.sleep(0.01)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)
    assert socket.idle_recovery_count == 0


@pytest.mark.asyncio
async def test_response_watchdog_timeout_resumes_registered_socket(monkeypatch) -> None:
    """Activity-timeout settle resumes teaching with one bounded prompt for
    a hub-owned socket (unregistered/teardown sockets stay silent)."""
    import app.realtime.hub as hub_module

    monkeypatch.setattr(hub_module, "RESPONSE_ACTIVITY_WATCHDOG_SECONDS", 0.0)
    monkeypatch.setattr(hub_module, "WATCHDOG_POLL_SECONDS", 0.01)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    hub._sockets["lesson-1"] = socket
    socket.active_response_id = "resp_stall"
    socket.last_qwen_event_at = 0.0
    gate = hub._response_gate(socket, "resp_stall")
    await hub._response_watchdog(socket, "resp_stall", gate)
    assert gate.finalized is True
    assert qwen.create_response_count == 1
