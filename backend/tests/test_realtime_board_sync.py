"""Hub-level speech/board synchronization: sync tagging + board.sync manifest.

End-to-end over the real registry and board service with scripted Qwen
events: board events arrive while audio is still gated (the premature-dump
bug), and the hub must (a) tag each board event with its response + spoken
anchor and (b) emit a board.sync manifest whose reveal samples increase
with the spoken anchors, before the first audio delta is released.
"""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from app.board.service import BoardService
from app.db.models import Lesson, User
from app.db.session import session_scope
from app.realtime.hub import (
    MSG_AUDIO_DELTA,
    MSG_AUDIO_TRUNCATED,
    MSG_BOARD_EVENT,
    MSG_BOARD_SYNC,
    LessonRealtimeHub,
    LessonSocket,
)

# 1200 samples per delta; 20 deltas == 48000 samples == 2s at 24 kHz.
DELTA_B64 = base64.b64encode(b"\x01\x00" * 1200).decode()
DELTA_COUNT = 20
TOTAL_SAMPLES = 1200 * DELTA_COUNT

TRANSCRIPT = (
    "Today we study photosynthesis. Photosynthesis is the process by which "
    "green plants manufacture their food using sunlight."
)
# word indices: photosynthesis(3) study photosynthesis -> 2, using sunlight -> second last


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        return None

    def of_type(self, msg_type: str) -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("type") == msg_type]


class ScriptedQwen:
    def __init__(self) -> None:
        self.function_outputs: list[tuple[str, str]] = []
        self.prompt_texts: list[str] = []
        self._queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        return None

    async def append_audio(self, payload_b64: str) -> None:
        return None

    async def append_image(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        return None

    async def clear_audio(self) -> None:
        return None

    async def create_response(self) -> None:
        return None

    async def cancel_response(self) -> None:
        return None

    async def update_turn_detection(self, turn_detection: Any) -> None:
        return None

    async def function_call_output(self, call_id: str, output: str, *, continue_response: bool = False) -> None:
        self.function_outputs.append((call_id, output))

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)

    async def iterate(self):
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    async def aclose(self) -> None:
        await self._queue.put(None)

    def push(self, event: dict) -> None:
        self._queue.put_nowait(event)


async def _setup() -> tuple[LessonRealtimeHub, LessonSocket, FakeWs, ScriptedQwen, str]:
    async with session_scope() as db:
        user = await db.get(User, "student-1")
        if user is None:
            user = User(
                id="student-1",
                email="student-1@example.com",
                password_hash="x",
                display_name="Student 1",
            )
            db.add(user)
            await db.flush()
        lesson = Lesson(
            student_id=user.id,
            topic="Photosynthesis",
            subject="Biology",
            learning_level="beginner",
            duration_minutes=20,
            status="live",
        )
        db.add(lesson)
        await db.flush()
        lesson_id = lesson.id

    hub = LessonRealtimeHub()
    hub.set_board_service(BoardService())
    ws = FakeWs()
    qwen = ScriptedQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,
        startup_has_board_event=True,
        startup_has_visual_event=True,
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)
    return hub, socket, ws, qwen, lesson_id


def _tool_call(call_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "response.function_call_arguments.done",
        "response_id": "r1",
        "call_id": call_id,
        "name": "write_on_board",
        "arguments": json.dumps(arguments),
    }


async def _push_audio(qwen: ScriptedQwen) -> None:
    for seq in range(DELTA_COUNT):
        qwen.push(
            {
                "type": "response.audio.delta",
                "response_id": "r1",
                "delta": DELTA_B64,
                "sequence": seq,
            }
        )


@pytest.mark.asyncio
async def test_board_events_tagged_and_manifest_precedes_audio() -> None:
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    await _push_audio(qwen)
    qwen.push(_tool_call("c1", {"text": "Photosynthesis", "style": "h2", "anchor_phrase": "study photosynthesis"}))
    qwen.push(
        _tool_call(
            "c2",
            {
                "text": "Photosynthesis is the process by which green plants manufacture food using sunlight.",
                "style": "definition",
                "anchor_phrase": "using sunlight",
            },
        )
    )
    qwen.push(
        {
            "type": "response.audio_transcript.done",
            "response_id": "r1",
            "speaker": "tutor",
            "transcript": TRANSCRIPT,
        }
    )
    qwen.push({"type": "response.audio.done", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})

    # Wait for the gated audio flush, then end the stream.
    for _ in range(1000):  # generous budget: full-suite runs contend for SQLite
        if ws.of_type(MSG_AUDIO_DELTA) and ws.of_type(MSG_BOARD_SYNC):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    # Board events are published promptly (persistence path unchanged) but
    # now carry the owning response + spoken anchor.
    board_events = ws.of_type(MSG_BOARD_EVENT)
    assert len(board_events) == 2
    syncs = [msg["event"]["sync"] for msg in board_events]
    assert [s["response_id"] for s in syncs] == ["r1", "r1"]
    assert [s["anchor_phrase"] for s in syncs] == ["study photosynthesis", "using sunlight"]
    assert all(s["synchronization_mode"] == "phrase_anchor" for s in syncs)

    # Manifest: totals + increasing reveal samples matching anchor order.
    manifests = ws.of_type(MSG_BOARD_SYNC)
    assert len(manifests) == 1
    manifest = manifests[0]
    assert manifest["response_id"] == "r1"
    assert manifest["total_samples"] == TOTAL_SAMPLES
    entries = manifest["events"]
    assert len(entries) == 2
    words = TRANSCRIPT.lower().replace(".", " ").split()
    assert entries[0]["anchor_word_index"] == 2
    assert entries[1]["anchor_word_index"] == len(words) - 2
    assert entries[0]["reveal_sample"] < entries[1]["reveal_sample"]
    assert all(0 <= e["reveal_sample"] <= TOTAL_SAMPLES for e in entries)

    # Manifest precedes the first released audio delta.
    first_audio = ws.of_type(MSG_AUDIO_DELTA)[0]
    assert ws.sent.index(manifest) < ws.sent.index(first_audio)
    assert len(ws.of_type(MSG_AUDIO_DELTA)) == DELTA_COUNT


@pytest.mark.asyncio
async def test_tool_only_response_events_adopted_by_speaking_continuation() -> None:
    """Real hub flow: tool call in a silent response, speech in the next one.

    Regression: board events were tagged to the tool-only response (zero
    audio) and held by clients forever because that response never speaks.
    The hub must defer their manifest and adopt them into the speaking
    continuation response.
    """
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    # r1: tool-only response (mirrors production Qwen behaviour).
    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push(
        _tool_call(
            "c1",
            {
                "text": "How to Solve Matrices",
                "style": "h2",
                "anchor_phrase": "welcome to matrices",
            },
        )
    )
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})

    # Wait until the board event has actually been broadcast for r1.
    for _ in range(1000):  # generous budget: full-suite runs contend for SQLite
        if ws.of_type(MSG_BOARD_EVENT):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert ws.of_type(MSG_BOARD_SYNC) == [], "no manifest for a silent tool response"

    # r2: the speaking continuation response. Transcript deltas (``delta``
    # field, as on the real wire) interleave with audio deltas, so the
    # hub can causally mark each word's sample segment.
    qwen.push({"type": "response.created", "response": {"id": "r2", "status": "in_progress"}})
    for seq in range(DELTA_COUNT):
        qwen.push(
            {
                "type": "response.audio.delta",
                "response_id": "r2",
                "delta": DELTA_B64,
                "sequence": seq,
            }
        )
        if seq == 4:
            qwen.push(
                {
                    "type": "response.output_audio_transcript.delta",
                    "response_id": "r2",
                    "delta": "Welcome to matrices today. ",
                }
            )
        if seq == 14:
            qwen.push(
                {
                    "type": "response.output_audio_transcript.delta",
                    "response_id": "r2",
                    "delta": "A matrix is a grid of numbers.",
                }
            )
    qwen.push(
        {
            "type": "response.audio_transcript.done",
            "response_id": "r2",
            "speaker": "tutor",
            "transcript": "Welcome to matrices today. A matrix is a grid of numbers.",
        }
    )
    qwen.push({"type": "response.audio.done", "response_id": "r2"})
    qwen.push({"type": "response.done", "response": {"id": "r2", "status": "completed"}})

    for _ in range(1000):  # generous budget: full-suite runs contend for SQLite
        if ws.of_type(MSG_AUDIO_DELTA):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    # The board event still names its producing (silent) response...
    board_events = ws.of_type(MSG_BOARD_EVENT)
    assert len(board_events) == 1
    assert board_events[0]["event"]["sync"]["response_id"] == "r1"
    assert board_events[0]["event"]["sync"]["anchor_phrase"] == "welcome to matrices"

    # ...but the manifest is issued under the speaking response, resolved
    # against ITS transcript (anchor at word 0) and audio totals.
    manifests = ws.of_type(MSG_BOARD_SYNC)
    assert len(manifests) == 1
    manifest = manifests[0]
    assert manifest["response_id"] == "r2"
    assert manifest["total_samples"] == TOTAL_SAMPLES
    entries = manifest["events"]
    assert len(entries) == 1
    assert entries[0]["anchor_word_index"] == 0
    # Causal segment: "Welcome" is word 0 of its delta segment; its mark
    # is interpolated inside that segment (end of its word slot), never
    # the segment start shared by every word in the delta.
    assert entries[0]["synchronization_mode"] == "causal_segment"
    assert entries[0]["reveal_sample"] == 1500
    first_audio = ws.of_type(MSG_AUDIO_DELTA)[0]
    assert ws.sent.index(manifest) < ws.sent.index(first_audio)


@pytest.mark.asyncio
async def test_missing_transcript_manifest_uses_sequential_fallback() -> None:
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    await _push_audio(qwen)
    qwen.push(_tool_call("c1", {"text": "Gravity", "style": "h2"}))
    qwen.push({"type": "response.audio.done", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})

    for _ in range(1000):  # generous budget: full-suite runs contend for SQLite
        if ws.of_type(MSG_AUDIO_DELTA):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    manifests = ws.of_type(MSG_BOARD_SYNC)
    assert len(manifests) == 1
    entries = manifests[0]["events"]
    assert len(entries) == 1
    assert entries[0]["synchronization_mode"] == "sequential_fallback"
    assert entries[0]["anchor_word_index"] is None
    assert 0 <= entries[0]["reveal_sample"] <= TOTAL_SAMPLES


@pytest.mark.asyncio
async def test_transcript_delta_field_drives_causal_manifest() -> None:
    """Real wire shape: transcript fragments live in ``delta``, interleaved
    with audio deltas. The hub must forward them and mark anchors causally
    (a long silent explanation segment must push later anchors later)."""
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push(_tool_call("c1", {"text": "Photosynthesis", "style": "h2", "anchor_phrase": "study photosynthesis"}))
    qwen.push(_tool_call("c2", {"text": "Definition", "style": "definition", "anchor_phrase": "using sunlight"}))
    for seq in range(DELTA_COUNT):
        qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": DELTA_B64, "sequence": seq})
        if seq == 2:
            qwen.push({"type": "response.output_audio_transcript.delta", "response_id": "r1", "delta": "Today we study photosynthesis. "})
        if seq == 12:
            # Long pause/explanation (silent samples) before the next words.
            qwen.push({"type": "response.output_audio_transcript.delta", "response_id": "r1", "delta": "Photosynthesis is the process by which green plants manufacture their food "})
        if seq == 18:
            qwen.push({"type": "response.output_audio_transcript.delta", "response_id": "r1", "delta": "using sunlight."})
    qwen.push({"type": "response.audio_transcript.done", "response_id": "r1", "speaker": "tutor", "transcript": TRANSCRIPT})
    qwen.push({"type": "response.audio.done", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})

    for _ in range(1000):
        if ws.of_type(MSG_AUDIO_DELTA) and ws.of_type(MSG_BOARD_SYNC):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    manifests = ws.of_type(MSG_BOARD_SYNC)
    assert len(manifests) == 1
    entries = manifests[0]["events"]
    assert [e["synchronization_mode"] for e in entries] == ["causal_segment", "causal_segment"]
    # Within-segment interpolation: "study" is word 2 of 4 in the opening
    # segment [0, 3600] -> end of its slot == 2700 (not the shared segment
    # start 0). "using" is word 0 of 2 in the segment starting after seq
    # 12 (13 chunks == 15600) ending at seq 18 (22800) -> 19200.
    assert entries[0]["reveal_sample"] == 2700
    assert entries[1]["reveal_sample"] == 19200
    assert entries[0]["reveal_sample"] > 0
    assert entries[1]["reveal_sample"] > 13 * 1200
    # Transcript deltas were forwarded to the client as fragments.
    entries_ws = [m for m in ws.sent if m.get("type") == "transcript.entry"]
    assert any("study photosynthesis" in str(m.get("entry", {}).get("text") or "") for m in entries_ws)


async def test_unresolved_anchor_speaking_response_still_sends_manifest() -> None:
    """Board must never stay blank just because the spoken words do not
    match a derived anchor verbatim: a sequential-fallback manifest is
    sent for every audio-bearing response and playback still gates it."""
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    qwen.push(_tool_call("c1", {"text": "d/dx(10) = 0", "style": "equation"}))
    for seq in range(DELTA_COUNT):
        qwen.push({"type": "response.audio.delta", "response_id": "r1", "delta": DELTA_B64, "sequence": seq})
        if seq == 6:
            # Tutor says the idea in different words than the board text.
            qwen.push({
                "type": "response.output_audio_transcript.delta",
                "response_id": "r1",
                "delta": "The derivative of a constant is zero. ",
            })
    qwen.push({
        "type": "response.audio_transcript.done",
        "response_id": "r1",
        "speaker": "tutor",
        "transcript": "The derivative of a constant is zero.",
    })
    qwen.push({"type": "response.audio.done", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "completed"}})

    for _ in range(1000):
        if ws.of_type(MSG_BOARD_SYNC):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    manifests = ws.of_type(MSG_BOARD_SYNC)
    assert len(manifests) == 1, "audio response must always carry a board manifest"
    entry = manifests[0]["events"][0]
    assert entry["synchronization_mode"] == "sequential_fallback"
    assert entry["confidence"] == "low"
    assert entry["anchor_word_index"] is None
    assert 0 <= entry["reveal_sample"] <= TOTAL_SAMPLES
    assert ws.sent.index(manifests[0]) < ws.sent.index(ws.of_type(MSG_AUDIO_DELTA)[0])


async def test_page_transition_request_dedupes_and_rejects_stale() -> None:
    hub, socket, ws, qwen, lesson_id = await _setup()
    async with session_scope() as db:
        await BoardService().append_event(
            db, lesson_id, "write_text",
            {"text": "Page one line", "position": {"x": 0.05, "y": 0.1}, "size": {"w": 0.4, "h": 0.08}},
        )
    ws.sent.clear()

    await hub._handle_page_transition_request(socket, lesson_id, {
        "transition_id": "pt-1", "at_sequence": 1, "reason": "client_full",
    })
    await hub._handle_page_transition_request(socket, lesson_id, {
        "transition_id": "pt-1", "at_sequence": 1, "reason": "client_full",
    })
    transitions = [
        m for m in ws.sent
        if m.get("type") == MSG_BOARD_EVENT
        and (m.get("event") or {}).get("type") == "clear"
        and ((m.get("event") or {}).get("payload") or {}).get("page_transition") is True
    ]
    # One committed transition (first broadcast) + one idempotent resend.
    assert len(transitions) == 2
    assert transitions[0]["event"]["event_id"] == transitions[1]["event"]["event_id"]
    payload = transitions[0]["event"]["payload"]
    assert payload["from_page"] == 0 and payload["to_page"] == 1
    assert payload["transition_id"] == "pt-1"
    # The allocation carries its continuous world origin so reconnecting
    # clients compose the same canvas instead of re-deriving a page grid.
    assert payload["world_origin_x"] >= 0.44

    # Stale request (at_sequence already covered) allocates nothing.
    ws.sent.clear()
    await hub._handle_page_transition_request(socket, lesson_id, {
        "transition_id": "pt-stale", "at_sequence": 1, "reason": "client_full",
    })
    assert ws.of_type(MSG_BOARD_EVENT) == []

    # Ack is recorded.
    await hub._handle_page_transition_ack(socket, lesson_id, {
        "transition_id": "pt-1", "sequence": transitions[0]["event"]["sequence"],
    })
    assert socket.last_page_transition_ack_id == "pt-1"

    # Previous page content survives on page 0.
    async with session_scope() as db:
        document = await BoardService().reconstruct_document(db, lesson_id)
    assert int(document["active_page"]) == 1
    texts = [(e.get("payload") or {}).get("text") for e in document["elements"]]
    assert "Page one line" in texts


def test_release_unflushed_reorphans_adopted_events_for_next_speaker() -> None:
    """Live bug 2026-12-12: a speaking response that adopted a silent tool
    response's board event was cancelled (barge-in) before its manifest
    flushed; discarding its tracker lost the event forever and wedged the
    client's reveal queue (board stayed blank despite ok writes)."""
    from app.realtime.board_sync import ResponseBoardSyncRegistry

    registry = ResponseBoardSyncRegistry()
    silent = registry.get_or_create("r_tool")
    assert silent is not None
    assert silent.register_event(
        {"event_id": "evt_1", "sequence": 2, "anchor_phrase": "Nikola Tesla"}
    )
    speaker = registry.get_or_create("r_speaker")
    assert speaker is not None
    assert registry.adopt_orphans_into("r_speaker") == ["r_tool"]
    speaker.add_audio_samples(24000)  # speaking response had started sounding

    assert registry.release_unflushed("r_speaker") == ["r_speaker"]
    assert registry.get("r_speaker") is None

    nxt = registry.get_or_create("r_next")
    assert nxt is not None
    adopted = registry.adopt_orphans_into("r_next")
    assert adopted, "released events must be adoptable by the next speaker"
    assert [r["event_id"] for r in nxt.events] == ["evt_1"]

    # Flushed trackers (manifest already sent) are NOT re-orphaned.
    nxt.flushed = True
    nxt.register_event({"event_id": "evt_2", "sequence": 3, "anchor_phrase": "AC"})
    assert registry.release_unflushed("r_next") == []
    assert registry.get("r_next") is None


def test_equation_latex_payload_is_cleaned() -> None:
    """Live bug 2026-12-12: equation payloads stored latex WITH \(...\)
    delimiters (and prose prefixes), which the client TeX parser cannot
    render. The payload latex must be bare math source."""
    from app.board.schemas import WriteOnBoardArgs

    def latex_of(text: str) -> str:
        args = WriteOnBoardArgs.model_validate({"text": text, "style": "equation"})
        return args.build_payload()["latex"]

    assert latex_of(r"\(\int \frac{-4}{x} dx = -4 \ln|x|\)") == r"\int \frac{-4}{x} dx = -4 \ln|x|"
    assert latex_of(r"Final answer: \(-4 \ln|x| + \frac{3}{x-1} + C\)") == r"-4 \ln|x| + \frac{3}{x-1} + C"
    assert latex_of(r"$$x^2 + 1$$") == "x^2 + 1"
    assert latex_of("x^2 + 1") == "x^2 + 1"


async def test_cancelled_response_sends_truncated_and_no_audio() -> None:
    hub, socket, ws, qwen, lesson_id = await _setup()
    task = asyncio.create_task(hub._qwen_loop(socket, lesson_id))

    qwen.push({"type": "response.created", "response": {"id": "r1", "status": "in_progress"}})
    await _push_audio(qwen)
    qwen.push(_tool_call("c1", {"text": "Photosynthesis", "style": "h2"}))
    qwen.push({"type": "response.cancelled", "response_id": "r1"})
    qwen.push({"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})

    for _ in range(1000):  # generous budget: full-suite runs contend for SQLite
        if ws.of_type(MSG_AUDIO_TRUNCATED):
            break
        await asyncio.sleep(0.01)
    await qwen.aclose()
    await asyncio.wait_for(task, timeout=5)

    assert ws.of_type(MSG_AUDIO_TRUNCATED)
    assert ws.of_type(MSG_AUDIO_DELTA) == []
    # No manifest for a cancelled response: nothing was ever released.
    assert ws.of_type(MSG_BOARD_SYNC) == []
