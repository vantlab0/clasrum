"""Focused tests: compact tool results, provider usage parsing, Qwen rollover."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

import app.realtime.hub as hub_module
from app.graph.state import compact_tool_result
from app.realtime.hub import (
    MSG_AUDIO_DELTA,
    LessonRealtimeHub,
    LessonSocket,
    ToolCallState,
    _usage_details_from_response_done,
)


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        return None


class FakeQwen:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.instructions = ""
        self.tools: list[dict] = []
        self.create_response_count = 0
        self.prompt_texts: list[str] = []
        self.audio_frames: list[str] = []
        self.closed = False

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        self.instructions = instructions
        self.tools = tools

    async def append_audio(self, payload_b64: str) -> None:
        self.audio_frames.append(payload_b64)

    async def append_image(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        return None

    async def clear_audio(self) -> None:
        return None

    async def cancel_response(self) -> None:
        return None

    async def update_turn_detection(self, turn_detection) -> None:
        return None

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)

    async def function_call_output(self, call_id: str, output: str, *, continue_response: bool = False) -> None:
        return None

    async def create_response(self) -> None:
        self.create_response_count += 1

    async def iterate(self):
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        self.closed = True
        self.queue.put_nowait(None)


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


def test_compact_tool_result_excludes_history_and_memory() -> None:
    state = {
        "topic": "Fractions",
        "status": "live",
        "current_concept": "c2",
        "completed_concepts": ["c1"],
        "pending_concepts": ["c2", "c3"],
        "understanding_score": 0.42,
        "weak_areas": ["adding fractions"],
        "assessment_results": [
            {"student_answer": "1/2", "correct": True, "verdict": "correct", "feedback": "good"},
            {"student_answer": "old answer", "correct": False, "verdict": "incorrect"},
        ],
        "student_memory": {"observations": [{"observation": "secret observation"}]},
        "plan": {"concepts": [
            {"id": "c1", "title": "Meaning", "order": 1},
            {"id": "c2", "title": "Adding", "order": 2},
            {"id": "c3", "title": "Subtracting", "order": 3},
        ]},
    }
    result = compact_tool_result(state, tool_name="lesson_next_concept", args={})
    assert result["ok"] is True
    assert result["current_checkpoint_id"] == "c2"
    assert result["next_checkpoint_id"] == "c3"
    assert result["next_checkpoint_title"] == "Subtracting"
    assert result["is_finished"] is False
    assert result["completed_checkpoint_ids"] == ["c1"]
    encoded = json.dumps(result)
    for forbidden in ("understanding", "weak_areas", "assessment_results", "secret observation", "old answer"):
        assert forbidden not in encoded

    checked = compact_tool_result(
        state, tool_name="lesson_check_answer",
        args={"student_answer": "1/2", "verdict": "correct"},
    )
    assert checked["verdict"] == "correct"
    assert checked["correct"] is True
    assert "assessment_results" not in checked


def test_usage_details_split_and_unavailable() -> None:
    assert _usage_details_from_response_done({}) is None
    assert _usage_details_from_response_done({"type": "response.done", "response": {"id": "r"}}) is None
    details = _usage_details_from_response_done({
        "response": {"usage": {
            "input_tokens": 1200,
            "input_tokens_details": {"text_tokens": 900, "audio_tokens": 300},
            "output_tokens": 200,
            "total_tokens": 1400,
        }}
    })
    assert details == {
        "input_tokens": 1200, "text_tokens": 900, "audio_tokens": 300,
        "output_tokens": 200, "total_tokens": 1400,
    }


@pytest.mark.asyncio
async def test_rollover_defers_while_waiting_for_student(monkeypatch) -> None:
    hub = LessonRealtimeHub()
    made: list[FakeQwen] = []

    def factory() -> FakeQwen:
        qwen = FakeQwen()
        made.append(qwen)
        return qwen

    hub._qwen_factory = factory  # type: ignore[assignment]
    old = FakeQwen()
    socket = _socket(old)
    socket.waiting_for_student = True
    socket.responses_since_qwen_rollover = 99
    assert hub._schedule_qwen_rollover_if_due(socket, origin_response_id="r1", reason="test") is True
    await asyncio.sleep(0.2)
    if socket.qwen_rollover_task is not None:
        await asyncio.wait_for(socket.qwen_rollover_task, timeout=3)
    assert made == []  # no new session while a student answer is pending
    assert socket.qwen is old
    assert old.closed is False
    assert socket.qwen_rollover_in_progress is False


@pytest.mark.asyncio
async def test_rollover_replaces_session_and_flushes_pending_audio_once() -> None:
    hub = LessonRealtimeHub()
    made: list[FakeQwen] = []

    def factory() -> FakeQwen:
        qwen = FakeQwen()
        made.append(qwen)
        return qwen

    hub._qwen_factory = factory  # type: ignore[assignment]
    old = FakeQwen()
    socket = _socket(old)
    socket.pending_audio_frames = ["AA", "BB"]
    socket.qwen_task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    try:
        await hub._rollover_qwen_session(socket, origin_response_id="r1", reason="test")
        assert len(made) == 1
        new = made[0]
        assert socket.qwen is new
        assert old.closed is True
        assert socket.qwen_generation == 1
        # Buffered frames flushed exactly once, in order, to the new session.
        assert new.audio_frames == ["AA", "BB"]
        assert socket.pending_audio_frames == []
        # New session seeded with compact instructions only (no transcripts).
        assert "Current checkpoint" in new.instructions or "Lesson:" in new.instructions
        assert "do not greet again" in new.instructions.lower()
        # One minimal seed prompt on the fresh session (bare create on an
        # empty session may produce nothing in VAD mode), then one create.
        assert len(new.prompt_texts) == 1 and "Continue teaching" in new.prompt_texts[0]
        assert new.create_response_count == 1
        assert socket.responses_since_qwen_rollover == 0
    finally:
        socket.closed.set()
        if socket.qwen_task is not None:
            socket.qwen_task.cancel()
            try:
                await socket.qwen_task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_rollover_proceeds_during_passive_vad_listening() -> None:
    hub = LessonRealtimeHub()
    made = []

    def factory():
        qwen = FakeQwen()
        made.append(qwen)
        return qwen

    hub._qwen_factory = factory
    old = FakeQwen()
    socket = _socket(old)
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.audio_appended_chunks = 5
    socket.last_student_speech_at = time.monotonic()  # recent bleed must not block passive rollover
    socket.pending_audio_frames = ["AA"]
    socket.qwen_task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    try:
        await hub._rollover_qwen_session(socket, origin_response_id="r1", reason="test")
        assert len(made) == 1
        assert socket.qwen is made[0]
        assert made[0].audio_frames == ["AA"]
        assert old.closed is True
    finally:
        socket.closed.set()
        if socket.qwen_task is not None:
            socket.qwen_task.cancel()
            try:
                await socket.qwen_task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_rollover_abort_flushes_buffered_audio_back_to_old_session(monkeypatch) -> None:
    hub = LessonRealtimeHub()
    made: list[FakeQwen] = []

    def factory() -> FakeQwen:
        qwen = FakeQwen()
        made.append(qwen)
        return qwen

    hub._qwen_factory = factory  # type: ignore[assignment]
    old = FakeQwen()
    socket = _socket(old)
    socket.pending_audio_frames = ["CC"]

    async def fake_projection(_lesson_id: str) -> dict:
        # Student opens an answer turn while rollover preflight is running.
        socket.waiting_for_student = True
        return {"topic": "Fractions", "checkpoints": [], "current_checkpoint_id": None,
                "completed_checkpoint_ids": [], "remaining_checkpoint_ids": [], "status": "live"}

    monkeypatch.setattr(hub_module, "_classroom_projection_for_lesson", fake_projection)
    await hub._rollover_qwen_session(socket, origin_response_id="r1", reason="test")
    assert made == []
    assert socket.qwen is old
    assert old.closed is False
    # Buffered audio returned to the still-live session exactly once.
    assert old.audio_frames == ["CC"]
    assert socket.pending_audio_frames == []
    assert socket.qwen_rollover_in_progress is False


def _audio_deltas_sent(socket) -> list[dict]:
    return [m for m in socket.websocket.sent if m.get("type") == MSG_AUDIO_DELTA]


@pytest.mark.asyncio
async def test_long_response_streams_early_after_buffer_threshold() -> None:
    """Continuous long speech must start playing live, not wait for done."""
    import base64 as _b64

    hub = LessonRealtimeHub()
    socket = _socket(FakeQwen())
    gate = hub._response_gate(socket, "r1")
    assert gate is not None
    delta = _b64.b64encode(b"\x01\x00" * 4800).decode()  # 4800 samples
    # 5 chunks = 1.0s: below the 1.2s early-stream threshold, still gated.
    for seq in range(5):
        await hub._handle_audio_delta(
            socket, "lesson-1",
            {"type": "response.audio.delta", "response_id": "r1", "delta": delta, "sequence": seq},
            "r1",
        )
    assert _audio_deltas_sent(socket) == []  # below threshold: still gated
    assert gate.early_released is False
    for seq in range(5, 24):
        await hub._handle_audio_delta(
            socket, "lesson-1",
            {"type": "response.audio.delta", "response_id": "r1", "delta": delta, "sequence": seq},
            "r1",
        )
    assert gate.early_released is True
    assert len(_audio_deltas_sent(socket)) >= 19  # playing live, no done event yet


@pytest.mark.asyncio
async def test_early_stream_blocked_by_pending_tool_call() -> None:
    import base64 as _b64

    hub = LessonRealtimeHub()
    socket = _socket(FakeQwen())
    gate = hub._response_gate(socket, "r1")
    assert gate is not None
    call = ToolCallState(call_id="c1", name="write_on_board")
    gate.calls["c1"] = call  # submitted, not settled
    delta = _b64.b64encode(b"\x01\x00" * 4800).decode()
    for seq in range(35):
        await hub._handle_audio_delta(
            socket, "lesson-1",
            {"type": "response.audio.delta", "response_id": "r1", "delta": delta, "sequence": seq},
            "r1",
        )
    assert gate.early_released is False
    assert _audio_deltas_sent(socket) == []
    call.settled = True
    call.ok = True
    await hub._handle_audio_delta(
        socket, "lesson-1",
        {"type": "response.audio.delta", "response_id": "r1", "delta": delta, "sequence": 35},
        "r1",
    )
    assert gate.early_released is True
    assert len(_audio_deltas_sent(socket)) >= 30


@pytest.mark.asyncio
async def test_early_stream_blocked_by_wait_for_student() -> None:
    import base64 as _b64

    hub = LessonRealtimeHub()
    socket = _socket(FakeQwen())
    gate = hub._response_gate(socket, "r1")
    assert gate is not None
    gate.calls["c1"] = ToolCallState(call_id="c1", name="wait_for_student", settled=True, ok=True)
    delta = _b64.b64encode(b"\x01\x00" * 4800).decode()
    for seq in range(35):
        await hub._handle_audio_delta(
            socket, "lesson-1",
            {"type": "response.audio.delta", "response_id": "r1", "delta": delta, "sequence": seq},
            "r1",
        )
    assert gate.early_released is False
    assert _audio_deltas_sent(socket) == []
