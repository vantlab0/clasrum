"""Natural full-duplex interruption (Semantic VAD EC) regressions.

Provider semantics under test (Alibaba Qwen-Omni-Realtime docs):
``input_audio_buffer.speech_started`` while the tutor is responding is the
interruption moment -- the hub must cancel the tutor response and flush
playback immediately, preserve the student's in-flight input buffer, let
the provider commit on ``speech_stopped``, and consume the auto-response
exactly once even when the committed ack / passive-listen reopen race
``response.created``.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

import app.realtime.hub as hub_module
from app.realtime.hub import (
    CLIENT_AUDIO_START,
    MSG_AUDIO_DELTA,
    MSG_AUDIO_TRUNCATED,
    MSG_MIC_UNLOCK,
    MSG_USER_SPEECH_STARTED,
    LessonRealtimeHub,
    LessonSocket,
    _is_direct_student_question,
)


class FakeWs:
    def __init__(self, send_delay: float = 0.0) -> None:
        self.sent: list[dict[str, Any]] = []
        self.send_delay = send_delay

    async def send_json(self, payload: dict) -> None:
        if self.send_delay and payload.get("type") == MSG_AUDIO_DELTA:
            await asyncio.sleep(self.send_delay)
        self.sent.append(payload)

    def of_type(self, msg_type: str) -> list[dict]:
        return [m for m in self.sent if m.get("type") == msg_type]


class FakeQwen:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.create_response_count = 0
        self.cancel_response_count = 0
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
        self.cancel_response_count += 1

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


def _socket(qwen: FakeQwen, ws: FakeWs | None = None) -> LessonSocket:
    return LessonSocket(
        websocket=ws or FakeWs(),
        lesson_id="lesson-1",
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,  # type: ignore[arg-type]
        startup_has_board_event=True,
        startup_has_visual_event=True,
        turn_detection_server_vad=True,
    )


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not met before timeout")


def _delta(response_id: str, sequence: int, data: str = "AAAA") -> dict:
    return {
        "type": "response.audio.delta",
        "response_id": response_id,
        "delta": data,
        "sequence": sequence,
    }


@pytest.mark.asyncio
async def test_speech_started_cancels_tutor_and_preserves_student_buffer() -> None:
    """Barge-in while tutor audio is buffered: cancel now, flush the gate,
    tell the client to interrupt, never clear/commit the student buffer."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_2"
    socket.student_turn_counter = 2
    socket.active_response_id = "r1"
    socket.tutor_response_active = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    # Tutor response r1 is already generating (preset above); its first
    # delta is buffered behind the manifest gate.
    qwen.push(_delta("r1", 0))
    await _wait_for(
        lambda: (socket.response_gates.get("r1") or None) is not None
        and socket.response_gates["r1"].had_audio
    )
    assert ws.of_type(MSG_AUDIO_DELTA) == [], "audio still gated behind the manifest"

    qwen.push({
        "type": "input_audio_buffer.speech_started",
        "item_id": "item_barge_1",
    })
    await _wait_for(lambda: qwen.cancel_response_count == 1)
    await _wait_for(lambda: bool(ws.of_type(MSG_USER_SPEECH_STARTED)))
    started = ws.of_type(MSG_USER_SPEECH_STARTED)[0]
    assert started["interrupt"] is True
    assert started["response_id"] == "r1"
    assert started["item_id"] == "item_barge_1"
    # Immediate local stop: generation cancelled, gate discarded, barrier
    # against automatic teaching resume while the student speaks.
    assert socket.active_response_id is None
    assert socket.tutor_response_active is False
    assert socket.waiting_for_student is True
    assert socket.response_gates["r1"].discarded is True
    assert socket.board_syncs.get("r1") is None, "board sync for interrupted speech is dropped"
    truncated = ws.of_type(MSG_AUDIO_TRUNCATED)
    assert [m["response_id"] for m in truncated] == ["r1"]
    # The student's in-flight utterance survives cancellation untouched.
    assert qwen.clear_audio_count == 0
    assert qwen.commit_count == 0
    assert socket.vad_provider_item_id == "item_barge_1"
    assert socket.audio_turn_active is True

    # Late audio from the cancelled response must never play.
    qwen.push(_delta("r1", 1))
    await asyncio.sleep(0.05)
    assert ws.of_type(MSG_AUDIO_DELTA) == []

    # Repeated speech_started (provider may re-fire while detecting) is a
    # no-op: no second cancel, no cancelling of a future response.
    qwen.push({
        "type": "input_audio_buffer.speech_started",
        "item_id": "item_barge_1",
    })
    await asyncio.sleep(0.05)
    assert qwen.cancel_response_count == 1
    # Repeat flush signal is idempotent on the client (nothing left playing).
    assert ws.of_type(MSG_USER_SPEECH_STARTED)[-1]["interrupt"] is True
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_speech_started_with_create_in_flight_never_sends_cancel() -> None:
    """Live bug (2026-12-12): speech_started arrived while only a hub
    response.create was in flight (no response.created id yet). Sending
    response.cancel made Qwen error 'Cannot cancel response before
    response.created' and the hub forwarded qwen_unavailable to the
    client. The interruption must be purely local in that window."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.active_student_turn_id = "student_turn_16"
    socket.response_request_pending = True
    socket.response_create_in_flight = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_started", "item_id": "item_pending"})
    await _wait_for(lambda: socket.waiting_for_student is True)
    await asyncio.sleep(0.05)
    assert qwen.cancel_response_count == 0
    # No known response id to cancel provider-side, but the client flush
    # signal still fires (it may be playing a finalized response's audio).
    assert ws.of_type(MSG_USER_SPEECH_STARTED)[0]["interrupt"] is True
    assert ws.of_type(MSG_USER_SPEECH_STARTED)[0]["response_id"] is None
    assert socket.response_request_pending is False  # guard cleared locally
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_transient_provider_errors_are_not_forwarded_to_client() -> None:
    """Live 2026-12-12 19:07/19:08: 'Unknown function call id' (our late ack
    raced Qwen forgetting the call) and a DASHSCOPE InternalError 50002 were
    forwarded as qwen_unavailable, making the client drop + reconnect
    mid-lesson (3 leases in a minute). Both are benign/transient here: the
    response watchdog recovers the turn without surfacing to the student."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({
        "type": "error",
        "error": {"type": "invalid_request_error", "message": "Unknown function call id: call_abc123"},
    })
    qwen.push({
        "type": "error",
        "error": {"code": "50002", "message": "<50002> InternalError.Algo.ModelServingError: Internal Error"},
    })
    await asyncio.sleep(0.15)
    assert [m for m in ws.sent if m.get("type") == "error"] == []
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_cannot_cancel_error_is_not_forwarded_to_client() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "Cannot cancel response before response.created",
            "param": "response",
        },
    })
    await asyncio.sleep(0.1)
    assert [m for m in ws.sent if m.get("type") == "error"] == []
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_speech_started_without_active_response_still_flushes_client() -> None:
    """Playback-phase barge-in (live 2026-12-12 15:39:53): generation is
    done and no backend response is active, but the client may still be
    playing queued audio. speech_started must still flush the client and
    raise the no-auto-resume barrier -- without any provider cancel."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.active_student_turn_id = "student_turn_1"
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_started", "item_id": "item_1"})
    await _wait_for(lambda: bool(ws.of_type(MSG_USER_SPEECH_STARTED)))
    assert qwen.cancel_response_count == 0
    assert ws.of_type(MSG_USER_SPEECH_STARTED)[0]["interrupt"] is True
    assert ws.of_type(MSG_USER_SPEECH_STARTED)[0]["response_id"] is None
    assert socket.waiting_for_student is True
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_student_turn_stays_open_until_speech_stopped() -> None:
    """Long utterance with natural pauses: nothing commits/clears while the
    student is still speaking; only speech_stopped ends the turn."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_7"
    socket.student_turn_counter = 7
    socket.active_response_id = "r1"
    socket.tutor_response_active = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_started", "item_id": "item_long"})
    await _wait_for(lambda: qwen.cancel_response_count == 1)
    # Natural pauses inside the utterance must not endpoint anything.
    await asyncio.sleep(0.25)
    assert qwen.commit_count == 0
    assert qwen.clear_audio_count == 0
    assert socket.vad_turn_id is None
    assert socket.audio_turn_active is True
    qwen.push({"type": "input_audio_buffer.speech_stopped", "item_id": "item_long"})
    await _wait_for(lambda: socket.vad_turn_id == "student_turn_7")
    assert socket.vad_provider_item_id == "item_long"
    assert qwen.commit_count == 0, "provider auto-commit owns the commit in VAD mode"
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_committed_ack_before_created_survives_passive_reopen() -> None:
    """The reorder race: speech_stopped -> committed ack -> passive listen
    reopen (new active turn) -> response.created must still consume the
    ORIGINAL student turn, exactly once."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_4"
    socket.student_turn_counter = 4
    socket.mic_request_id = "listen_4"
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_stopped", "item_id": "item_4"})
    await _wait_for(lambda: socket.vad_turn_id == "student_turn_4")
    # Committed ack arrives BEFORE response.created.
    qwen.push({"type": "input_audio_buffer.committed", "item_id": "item_4"})
    await _wait_for(lambda: socket.vad_committed_turn_id == "student_turn_4")
    assert socket.vad_turn_id == "student_turn_4", "turn id retained until consumed"
    # Duplicate committed ack: ignored, no second response/prompt.
    qwen.push({"type": "input_audio_buffer.committed", "item_id": "item_4"})
    await asyncio.sleep(0.05)
    assert qwen.prompt_texts == []
    assert qwen.create_response_count == 0
    # Passive listen reopen mints a NEW active turn before the reply lands.
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "listen",
            "request_id": "listen_5",
        }),
    )
    assert socket.active_student_turn_id == "student_turn_5"
    assert socket.vad_turn_id == "student_turn_4"
    # The auto-response consumes the original turn, not the reopened one.
    qwen.push({"type": "response.created", "response": {"id": "r_answer"}})
    await _wait_for(lambda: socket.vad_response_for_turn_id == "student_turn_4")
    assert "student_turn_4" in socket.committed_turn_ids
    assert "student_turn_5" not in socket.committed_turn_ids
    assert socket.vad_committed_turn_id is None
    assert socket.vad_provider_item_id is None
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_committed_turn_watchdog_recovers_missing_auto_response(monkeypatch) -> None:
    """Committed ack but no response.created: recover exactly once (answer
    the committed utterance / resume teaching), never duplicate."""
    monkeypatch.setattr(hub_module, "VAD_TURN_WATCHDOG_SECONDS", 0.3)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_6"
    socket.student_turn_counter = 6
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "input_audio_buffer.speech_stopped", "item_id": "item_6"})
    await _wait_for(lambda: socket.vad_turn_id == "student_turn_6")
    qwen.push({"type": "input_audio_buffer.committed", "item_id": "item_6"})
    await _wait_for(lambda: socket.vad_committed_turn_id == "student_turn_6")
    await _wait_for(lambda: qwen.create_response_count == 1)
    assert len(qwen.prompt_texts) == 1
    assert "already in the conversation" in qwen.prompt_texts[0]
    await asyncio.sleep(0.4)
    assert qwen.create_response_count == 1, "recovery fires exactly once"
    assert len(qwen.prompt_texts) == 1
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_multiple_consecutive_interruptions() -> None:
    """Interrupt -> answer starts -> interrupt again: each cancels only the
    response active at its own speech_started."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_1"
    socket.student_turn_counter = 1
    socket.active_response_id = "r1"
    socket.tutor_response_active = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push(_delta("r1", 0))
    qwen.push({"type": "input_audio_buffer.speech_started", "item_id": "item_a"})
    await _wait_for(lambda: qwen.cancel_response_count == 1)
    qwen.push({"type": "input_audio_buffer.speech_stopped", "item_id": "item_a"})
    await _wait_for(lambda: socket.vad_turn_id == "student_turn_1")
    qwen.push({"type": "input_audio_buffer.committed", "item_id": "item_a"})
    await _wait_for(lambda: socket.vad_committed_turn_id == "student_turn_1")
    qwen.push({"type": "response.created", "response": {"id": "r2"}})
    await _wait_for(lambda: socket.vad_response_for_turn_id == "student_turn_1")
    assert socket.active_response_id == "r2"
    qwen.push(_delta("r2", 0))
    await _wait_for(
        lambda: (socket.response_gates.get("r2") or None) is not None
        and socket.response_gates["r2"].had_audio
    )
    # Second interruption targets r2 only. (clear_audio may legitimately
    # have run at r2's response.created for an empty post-commit buffer;
    # the interruption itself must never clear the student buffer.)
    clears_before = qwen.clear_audio_count
    qwen.push({"type": "input_audio_buffer.speech_started", "item_id": "item_b"})
    await _wait_for(lambda: qwen.cancel_response_count == 2)
    assert socket.active_response_id is None
    assert socket.response_gates["r2"].discarded is True
    assert {m["response_id"] for m in ws.of_type(MSG_AUDIO_TRUNCATED)} == {"r1", "r2"}
    assert qwen.clear_audio_count == clears_before
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


def test_direct_student_question_detection() -> None:
    assert _is_direct_student_question("What do you think, David?", "David")
    assert _is_direct_student_question("Do you understand that part before I continue?", "David")
    assert _is_direct_student_question("Shall we try one together?", "")
    assert _is_direct_student_question("David, are you ready?", "David")
    assert not _is_direct_student_question("Why does the denominator factor?", "David")
    assert not _is_direct_student_question("Photosynthesis converts light into chemical energy.", "David")
    assert not _is_direct_student_question("David discovered this in 1642.", "David")
    assert not _is_direct_student_question("", "David")


@pytest.mark.asyncio
async def test_direct_question_without_wait_tool_synthesizes_wait() -> None:
    """Strict rule safety net: tutor asks the student directly but never
    calls wait_for_student — hub must unlock the mic, pause auto-continue
    (no new response.create), and arm the wait timeout."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs()
    socket = _socket(qwen, ws)
    socket.student_display_name = "David"
    socket.startup_has_board_event = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    qwen.push({"type": "response.created", "response": {"id": "r1"}})
    qwen.push(_delta("r1", 0))
    qwen.push({
        "type": "response.audio_transcript.done",
        "response_id": "r1",
        "transcript": "What do you think, David?",
    })
    qwen.push({"type": "response.audio.done", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    await _wait_for(lambda: bool(ws.of_type(MSG_MIC_UNLOCK)))
    unlock = ws.of_type(MSG_MIC_UNLOCK)[0]
    assert unlock["request_id"].startswith("hubwait_")
    assert socket.waiting_for_student is True
    assert socket.mic_request_id == unlock["request_id"]
    await asyncio.sleep(0.1)
    assert qwen.create_response_count == 0  # auto-continue skipped while waiting
    if socket.answer_wait_task is not None:
        socket.answer_wait_task.cancel()
    qwen.queue.put_nowait(None)
    await asyncio.wait_for(task, timeout=3)


@pytest.mark.asyncio
async def test_student_wait_timeout_resumes_teaching_in_passive_mode(monkeypatch) -> None:
    """A student wait (question/'I'm hearing you') with an open passive
    listen turn must resume teaching after the timeout — the old one-shot
    guard required audio_turn_active=False, which passive VAD never has."""
    monkeypatch.setattr(hub_module, "ANSWER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(hub_module, "STUDENT_WAIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    socket.audio_turn_active = True  # passive listen stays open in VAD mode
    socket.mic_unlocked = True
    socket.mic_request_id = "req_wait"
    socket.student_turn_origin = "barge_in"
    socket.last_student_speech_at = 0.0
    hub._arm_student_wait_timeout(socket)
    await _wait_for(lambda: qwen.create_response_count == 1)
    assert len(qwen.prompt_texts) == 1
    assert "did not answer" in qwen.prompt_texts[0]
    assert socket.waiting_for_student is False


@pytest.mark.asyncio
async def test_student_wait_timeout_defers_while_student_speaking(monkeypatch) -> None:
    monkeypatch.setattr(hub_module, "ANSWER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(hub_module, "STUDENT_WAIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    socket.audio_turn_active = True
    socket.mic_unlocked = True
    socket.mic_request_id = "req_wait2"
    socket.last_student_speech_at = time.monotonic()
    hub._arm_student_wait_timeout(socket)
    await asyncio.sleep(0.12)
    socket.last_student_speech_at = time.monotonic()  # student still speaking
    await asyncio.sleep(0.12)
    assert qwen.create_response_count == 0  # deferred by recent speech
    await _wait_for(lambda: qwen.create_response_count == 1)


@pytest.mark.asyncio
async def test_classwork_wait_timeout_reminds_and_keeps_waiting(monkeypatch) -> None:
    """Classwork silence must never complete/advance: timeout sends a
    gentle reminder prompt and restores the wait (auto-continue stays off)."""
    monkeypatch.setattr(hub_module, "CLASSWORK_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(hub_module, "STUDENT_WAIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    socket.audio_turn_active = True
    socket.mic_unlocked = True
    socket.mic_request_id = "req_cw"
    socket.wait_kind = "classwork"
    socket.last_student_speech_at = 0.0
    hub._arm_student_wait_timeout(socket)
    await _wait_for(lambda: qwen.create_response_count == 1)
    assert qwen.prompt_texts and "still working" in qwen.prompt_texts[0]
    assert socket.waiting_for_student is True  # restored after reminder
    assert socket.answer_wait_task is not None
    socket.answer_wait_task.cancel()


@pytest.mark.asyncio
async def test_student_wait_timeout_stands_down_when_provider_segmented(monkeypatch) -> None:
    monkeypatch.setattr(hub_module, "ANSWER_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(hub_module, "STUDENT_WAIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.waiting_for_student = True
    socket.audio_turn_active = True
    socket.mic_unlocked = True
    socket.mic_request_id = "req_wait3"
    socket.vad_turn_id = "student_turn_9"  # provider segmented; its flow owns the turn
    hub._arm_student_wait_timeout(socket)
    await asyncio.sleep(0.3)
    assert qwen.create_response_count == 0
    assert qwen.prompt_texts == []


@pytest.mark.asyncio
async def test_local_barge_fallback_commits_buffered_utterance(monkeypatch) -> None:
    """Live failure (2026-12-12 18:10): student spoke over tutor bleed, the
    tutor stopped locally, but provider semantic VAD never segmented the
    mixed buffer, so the words never reached Qwen as a turn. A keep-window
    session.interrupt with buffered chunks must arm a fallback commit that
    fires exactly once when speech settles and the provider stayed silent."""
    monkeypatch.setattr(hub_module, "LOCAL_BARGE_COMMIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_5"
    socket.student_turn_counter = 5
    socket.audio_appended_chunks = 12
    socket.mic_request_id = "listen_5"
    socket.active_response_id = "r1"
    socket.tutor_response_active = True
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": "session.interrupt", "keep_mic_unlocked": True}),
    )
    assert qwen.cancel_response_count == 1
    assert socket.pending_commit_turn_id == "student_turn_5"
    assert socket.pending_commit_manual is False
    # Flutter immediately reopens passive listen (new backend turn, chunks 0).
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": CLIENT_AUDIO_START, "reason": "listen", "request_id": "listen_6"}),
    )
    assert socket.active_student_turn_id == "student_turn_6"
    await _wait_for(lambda: qwen.commit_count == 1)
    assert socket.pending_commit_manual is True
    # Exactly one prompted response for the rescued utterance.
    await hub._on_audio_buffer_committed(
        socket, "lesson-1", {"type": "input_audio_buffer.committed", "item_id": "item_5"}
    )
    assert qwen.create_response_count == 1
    assert len(qwen.prompt_texts) == 1
    await asyncio.sleep(0.15)
    assert qwen.commit_count == 1


@pytest.mark.asyncio
async def test_local_barge_fallback_stands_down_when_provider_segments(monkeypatch) -> None:
    """If the provider segments the utterance itself (speech_stopped ->
    vad_turn_id), the fallback must never also commit (no duplicate)."""
    monkeypatch.setattr(hub_module, "LOCAL_BARGE_COMMIT_POLL_SECONDS", 0.05)
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_5"
    socket.student_turn_counter = 5
    socket.audio_appended_chunks = 12
    socket.mic_request_id = "listen_5"
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({"type": "session.interrupt", "keep_mic_unlocked": True}),
    )
    assert socket.pending_commit_turn_id == "student_turn_5"
    # Provider segments it shortly after (clean audio once tutor stopped).
    socket.vad_turn_id = "student_turn_5"
    socket.vad_committed_turn_id = "student_turn_5"
    await asyncio.sleep(0.3)
    assert qwen.commit_count == 0


@pytest.mark.asyncio
async def test_audio_start_barge_in_preserves_capturing_vad_turn() -> None:
    """Mic press during a hands-free capturing turn continues the same
    utterance: no buffer clear, no new turn id, chunk count preserved."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.mic_unlocked = True
    socket.audio_turn_active = True
    socket.student_turn_origin = "barge_in"
    socket.active_student_turn_id = "student_turn_3"
    socket.student_turn_counter = 3
    socket.audio_appended_chunks = 5
    socket.mic_request_id = "listen_3"
    socket.active_response_id = "r1"
    socket.tutor_response_active = True
    await hub._handle_client_text(
        socket,
        "lesson-1",
        json.dumps({
            "type": CLIENT_AUDIO_START,
            "reason": "barge_in",
            "request_id": "barge_press",
        }),
    )
    assert qwen.cancel_response_count == 1
    assert qwen.clear_audio_count == 0
    assert socket.active_student_turn_id == "student_turn_3"
    assert socket.student_turn_counter == 3
    assert socket.audio_appended_chunks == 5
    assert socket.mic_request_id == "barge_press"
    assert socket.active_response_id is None


def test_student_audio_forward_gate_echo_protection() -> None:
    """Continuous capture in VAD mode still requires an open, unlocked
    student turn; manual mode keeps the hard tutor-active block (echo)."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.tutor_response_active = True
    socket.audio_turn_active = True
    # VAD mode but mic locked: tutor echo can never be forwarded.
    socket.mic_unlocked = False
    assert hub._student_audio_forward_allowed(socket) is False
    # VAD mode, unlocked hands-free turn: provider VAD hears barge-ins.
    socket.mic_unlocked = True
    assert hub._student_audio_forward_allowed(socket) is True
    # Manual mode: tutor playback hard-blocks forwarding (echo protection).
    socket.turn_detection_server_vad = False
    socket.turn_detection_negotiated = False
    assert hub._student_audio_forward_allowed(socket) is False
    socket.tutor_response_active = False
    socket.active_response_id = None
    assert hub._student_audio_forward_allowed(socket) is True


@pytest.mark.asyncio
async def test_audio_gate_streams_incrementally_after_release() -> None:
    """Post-manifest deltas stream in order (concurrent with the flush pump
    and after it) instead of being dropped; finalized gates still drop."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    ws = FakeWs(send_delay=0.05)
    socket = _socket(qwen, ws)
    gate = hub._response_gate(socket, "r9")
    assert gate is not None
    hub._record_gate_done(
        gate,
        {"type": "response.done", "response": {"id": "r9", "status": "completed"}},
        "completed",
    )
    gate.done_event = None  # keep unfinalized: flush must not finalize here
    await hub._handle_audio_delta(socket, "lesson-1", _delta("r9", 0, "A"), "r9")
    assert ws.of_type(MSG_AUDIO_DELTA) == []
    flush_task = asyncio.create_task(
        hub._flush_audio_buffer(socket, gate, reason="test")
    )
    # Arrives while the pump is sending A: queued behind it, in order.
    await asyncio.sleep(0.01)
    await hub._handle_audio_delta(socket, "lesson-1", _delta("r9", 1, "B"), "r9")
    await asyncio.wait_for(flush_task, timeout=2)
    deltas = ws.of_type(MSG_AUDIO_DELTA)
    assert [d["sequence"] for d in deltas] == [0, 1]
    # Pump finished but response not finalized: next delta streams now.
    await hub._handle_audio_delta(socket, "lesson-1", _delta("r9", 2, "C"), "r9")
    assert [d["sequence"] for d in ws.of_type(MSG_AUDIO_DELTA)] == [0, 1, 2]
    # Duplicate streamed sequence is still deduped.
    await hub._handle_audio_delta(socket, "lesson-1", _delta("r9", 2, "C-dup"), "r9")
    assert len(ws.of_type(MSG_AUDIO_DELTA)) == 3
