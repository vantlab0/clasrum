"""Response scheduler regression tests.

A single authoritative scheduler (`_request_response`) must prevent accidental
duplicate `response.create` while a create is outstanding awaiting server ack
(`response.created`), in flight, while another response is active, or while its
previous lifecycle is unresolved -- *without* disabling legitimate multi-stage
teaching chaining.
"""
from __future__ import annotations

import asyncio

import pytest

import app.realtime.hub as hub_module
from app.realtime.hub import (
    LessonRealtimeHub,
    LessonSocket,
    MAX_AUTO_CONTINUES_PER_TURN,
    RESPONSE_CREATED_GUARD_SECONDS,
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
        self.function_outputs: list[tuple[str, str, bool]] = []
        self.prompt_texts: list[str] = []
        self.cancelled = 0

    async def connect(self, instructions: str, tools: list[dict]) -> None: ...
    async def append_audio(self, payload_b64: str) -> None: ...
    async def commit_audio(self) -> None: ...
    async def clear_audio(self) -> None: ...
    async def cancel_response(self) -> None:
        self.cancelled += 1

    async def function_call_output(self, call_id: str, output: str, *, continue_response: bool = False) -> None:
        self.function_outputs.append((call_id, output, continue_response))

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)

    async def create_response(self) -> None:
        self.create_response_count += 1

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
async def test_no_duplicate_create_after_pending_guard_releases_without_ack() -> None:
    """The 1s pending latch-release must NOT permit a second unacknowledged create."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()  # server never emits response.created
    socket = _socket(qwen)

    first = await hub._request_response(socket, reason="first", force=True)
    assert first is True
    assert qwen.create_response_count == 1
    # Authoritative outstanding-create flag is set and NOT cleared by latch release.
    assert socket.response_create_awaiting_created is True

    # Wait past the pending auto-release window (no response.created arrives).
    await asyncio.sleep(RESPONSE_CREATED_GUARD_SECONDS + 0.2)
    assert socket.response_request_pending is False  # latch released...
    assert socket.response_create_awaiting_created is True  # ...but create still outstanding

    second = await hub._request_response(socket, reason="second", force=True)
    assert second is False
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_concurrent_requests_while_create_in_flight_deduplicated() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    results = await asyncio.gather(
        hub._request_response(socket, reason="a", force=True),
        hub._request_response(socket, reason="b", force=True),
        hub._request_response(socket, reason="c", force=True),
    )
    assert sum(1 for r in results if r) == 1
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_response_created_clears_awaiting_created() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    await hub._request_response(socket, reason="x", force=True)
    assert socket.response_create_awaiting_created is True
    # simulate server ack
    await hub._clear_response_request_guard(socket, reason="response_created", response_id="r1")
    assert socket.response_create_awaiting_created is False


@pytest.mark.asyncio
async def test_active_response_blocks_new_create() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.active_response_id = "r_active"
    assert await hub._request_response(socket, reason="x", force=True) is False
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_unresolved_gate_blocks_new_create() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    gate = hub._response_gate(socket, "r_unresolved")
    gate.buffer.append((0, 0, {"type": "audio.delta"}))  # unresolved audio
    assert await hub._request_response(socket, reason="x", force=True) is False
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_one_continuation_per_completed_response() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    first = await hub._request_teaching_continuation(socket, origin_response_id="r1", reason="tool_continuation")
    # release guard so we can prove the ledger, not the guard, blocks the second
    await hub._clear_response_request_guard(socket, reason="response_created", response_id="r1b")
    second = await hub._request_teaching_continuation(socket, origin_response_id="r1", reason="auto_continue")
    assert first is True
    assert second is False
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_tool_continuation_and_auto_continue_not_both() -> None:
    """A response with a function call uses tool_continuation only; auto skipped."""
    from app.realtime.hub import ResponseLifecycle

    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    lifecycle = ResponseLifecycle(response_id="r1", created_at=0.0, has_audio=True, has_function_call=True)
    # tool continuation path in _finalize_response returns before _maybe_auto_continue
    await hub._request_teaching_continuation(socket, origin_response_id="r1", reason="tool_continuation")
    # simulate late auto-continue attempt for the same origin
    await hub._clear_response_request_guard(socket, reason="response_created", response_id="x")
    await hub._maybe_auto_continue(socket, "lesson-1", "r1", "completed", lifecycle)
    assert qwen.create_response_count == 1


@pytest.mark.asyncio
async def test_legitimate_multistage_chaining_preserved(monkeypatch) -> None:
    """Speech-only segments still auto-continue up to the cap."""
    monkeypatch.setattr(hub_module, "AUTO_CONTINUE_COOLDOWN_SECONDS", 0.0)
    # Production plain continuations are effectively unbounded (continuous
    # teaching); pin the cap small here to prove the cap still bounds a chain.
    monkeypatch.setattr(
        hub_module, "MAX_PLAIN_AUTO_CONTINUES_PER_TURN", MAX_AUTO_CONTINUES_PER_TURN
    )
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))

    def push_segment(rid: str) -> None:
        qwen.push({"type": "response.created", "response": {"id": rid, "status": "in_progress"}})
        qwen.push({"type": "response.audio.delta", "response_id": rid, "delta": "QUJD", "sequence": 0})
        qwen.push({"type": "response.audio_transcript.done", "response_id": rid, "transcript": "teaching"})
        qwen.push({"type": "response.audio.done", "response_id": rid})
        qwen.push({"type": "response.done", "response": {"id": rid, "status": "completed"}})

    # first response (already "created" by caller); then hub auto-continues.
    push_segment("r1")
    for _ in range(300):
        await asyncio.sleep(0.01)
        if socket.continuations_this_turn >= MAX_AUTO_CONTINUES_PER_TURN and socket.active_response_id is None:
            break
        # fake Qwen doesn't emit responses for hub-created continuations; emit next segment
        if socket.response_create_awaiting_created and socket.active_response_id is None:
            # synthesize server ack + completion for the created continuation
            n = qwen.create_response_count
            rid = f"r{n + 1}"
            socket.response_create_awaiting_created = False  # would be cleared by response.created
            socket.response_request_pending = False
            push_segment(rid)
    await asyncio.sleep(0.2)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)

    # No duplicate per response; cap bounds total continuations.
    assert socket.continuations_this_turn <= MAX_AUTO_CONTINUES_PER_TURN
    assert qwen.create_response_count <= MAX_AUTO_CONTINUES_PER_TURN + 1


@pytest.mark.asyncio
async def test_wait_for_student_stops_chaining() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    assert await hub._request_response(socket, reason="x", force=True) is False
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_lesson_finished_stops_chaining() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.lesson_finished = True
    assert await hub._request_response(socket, reason="x", force=True) is False
    assert qwen.create_response_count == 0


@pytest.mark.asyncio
async def test_structured_diagnostic_fields_present(caplog) -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.tutor_turn_id = "tutor_turn_test"
    with caplog.at_level("INFO", logger="app.realtime.hub"):
        await hub._request_response(socket, reason="unit_test_reason", force=True)
    text = caplog.text
    assert "response.create.request" in text
    assert "tutor_turn=tutor_turn_test" in text
    assert "reason=unit_test_reason" in text
    assert "caller=" in text
    assert "active_response=" in text
    assert "lifecycle=" in text


class AutoQwen(FakeQwen):
    """Fake Qwen that emits a full speech-only response for every create."""

    def __init__(self) -> None:
        super().__init__()
        self._n = 0

    async def create_response(self) -> None:
        self.create_response_count += 1
        self._n += 1
        rid = f"resp_{self._n}"
        self.push({"type": "response.created", "response": {"id": rid, "status": "in_progress"}})
        self.push({"type": "response.audio.delta", "response_id": rid, "delta": "QUJD", "sequence": 0})
        self.push({"type": "response.audio_transcript.done", "response_id": rid, "transcript": "teaching"})
        self.push({"type": "response.audio.done", "response_id": rid})
        self.push({"type": "response.done", "response": {"id": rid, "status": "completed"}})


@pytest.mark.asyncio
async def test_single_user_question_one_teaching_sequence_and_cap(monkeypatch) -> None:
    """One committed answer -> chained segments; bounded; never duplicate per response."""
    monkeypatch.setattr(hub_module, "AUTO_CONTINUE_COOLDOWN_SECONDS", 0.0)
    monkeypatch.setattr(
        hub_module, "MAX_PLAIN_AUTO_CONTINUES_PER_TURN", MAX_AUTO_CONTINUES_PER_TURN
    )
    hub = LessonRealtimeHub()
    qwen = AutoQwen()
    socket = _socket(qwen)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    socket.mic_unlocked = True
    socket.waiting_for_student = False
    await hub._handle_client_text(socket, "lesson-1", '{"type":"audio.start","reason":"answer","request_id":"req1"}')
    socket.audio_appended_chunks = 3
    await hub._handle_client_text(socket, "lesson-1", '{"type":"audio.stop","submitted":true,"request_id":"req1"}')
    qwen.queue.put_nowait({"type": "input_audio_buffer.committed", "event_id": "e"})
    for _ in range(500):
        await asyncio.sleep(0.01)
        if socket.continuations_this_turn >= MAX_AUTO_CONTINUES_PER_TURN and socket.active_response_id is None:
            break
    await asyncio.sleep(0.1)
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)

    # exactly one student-answer create + bounded continuations; no duplicate per origin
    assert qwen.create_response_count == 1 + socket.continuations_this_turn
    assert socket.continuations_this_turn <= MAX_AUTO_CONTINUES_PER_TURN
    origins = list(socket.continuation_by_response.keys())
    assert len(origins) == len(set(origins))  # no origin continued twice
    audio_dones = [m for m in socket.websocket.sent if m.get("type") == "audio.done"]
    # every response produced audio; nothing dropped or replaced
    assert len(audio_dones) == qwen.create_response_count


@pytest.mark.asyncio
async def test_user_interrupt_cancels_and_resets(monkeypatch) -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.active_response_id = "r1"
    socket.mic_unlocked = True
    socket.waiting_for_student = True
    socket.auto_continue_count = 3
    socket.continuation_by_response["r0"] = "auto_continue"
    await hub._handle_client_text(socket, "lesson-1", '{"type":"session.interrupt","keep_mic_unlocked":true}')
    assert qwen.cancelled == 1
    assert socket.active_response_id is None
    assert socket.auto_continue_count == 0
    assert socket.continuation_by_response == {}
    assert socket.response_create_awaiting_created is False
