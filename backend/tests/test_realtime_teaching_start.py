"""Tests for realtime automatic teaching startup and board event broadcasting."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.db.models import Lesson, User
from app.db.session import session_scope
from app.realtime.hub import (
    CLIENT_BOARD_CLEAR,
    CLIENT_BOARD_VIEWPORT_FULL,
    LessonRealtimeHub,
    LessonSocket,
)


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False
        self.close_code: int | None = None

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        self.closed = True
        self.close_code = code


class FakeQwen:
    def __init__(self) -> None:
        self.connected = False
        self.instructions: str | None = None
        self.tools: list[dict] | None = None
        self.prompt_texts: list[str] = []
        self.response_creates = 0
        self.commits = 0

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        self.connected = True
        self.instructions = instructions
        self.tools = tools

    async def append_audio(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        self.commits += 1

    async def create_response(self) -> None:
        self.response_creates += 1

    async def cancel_response(self) -> None:
        return None

    async def function_call_output(self, call_id: str, output: str) -> None:
        return None

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)
        self.response_creates += 1

    async def iterate(self):
        if False:
            yield {}
        return

    async def aclose(self) -> None:
        return None


async def _create_lesson(*, topic: str = "Photosynthesis", status: str = "live") -> str:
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
            topic=topic,
            subject="Biology",
            learning_level="beginner",
            duration_minutes=20,
            status=status,
        )
        db.add(lesson)
        await db.flush()
        return lesson.id


@pytest.mark.asyncio
async def test_initial_teaching_starts_for_fresh_lesson() -> None:
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)

    detail = {
        "topic": "Photosynthesis",
        "subject": "Biology",
        "learning_level": "beginner",
        "plan": {"concepts": [{"title": "Light"}]},
        "lesson_state": {},
    }
    board_envelope = {"last_sequence": 0, "revision": 0}

    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        await hub._maybe_start_initial_teaching(socket, lesson, detail, board_envelope, 0)

    assert len(qwen.prompt_texts) == 1
    prompt = qwen.prompt_texts[0]
    assert "Start the live lesson now" in prompt
    assert "Photosynthesis" in prompt
    assert "write_on_board" in prompt
    assert "lesson title" in prompt.lower()
    assert "illustrate_on_board" not in prompt
    assert "text only" in prompt.lower()
    assert "highlight" in prompt.lower()
    assert socket.initial_teaching_started is True


@pytest.mark.asyncio
async def test_initial_teaching_duplicate_prevention() -> None:
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)

    detail = {"topic": "Photosynthesis", "subject": "Biology", "learning_level": "beginner", "plan": {}, "lesson_state": {}}
    board_envelope = {"last_sequence": 0}

    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        await hub._maybe_start_initial_teaching(socket, lesson, detail, board_envelope, 0)
        await hub._maybe_start_initial_teaching(socket, lesson, detail, board_envelope, 0)

    assert len(qwen.prompt_texts) == 1


@pytest.mark.asyncio
async def test_initial_teaching_resume_does_not_restart() -> None:
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)

    detail = {
        "topic": "Photosynthesis",
        "subject": "Biology",
        "learning_level": "beginner",
        "plan": {},
        "lesson_state": {"current_concept": "chlorophyll"},
    }
    board_envelope = {"last_sequence": 3, "revision": 3}

    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        await hub._maybe_start_initial_teaching(socket, lesson, detail, board_envelope, 2)

    assert len(qwen.prompt_texts) == 1
    prompt = qwen.prompt_texts[0]
    assert "Resume this live lesson" in prompt
    assert "Do not repeat already completed content" in prompt
    assert "Start the live lesson now" not in prompt
    # Tiny-context reseeding: only the last taught concept, no state dump.
    assert "Last taught: chlorophyll" in prompt
    assert "Current lesson state" not in prompt
    assert len(prompt) < 900


@pytest.mark.asyncio
async def test_completed_lesson_does_not_auto_start() -> None:
    lesson_id = await _create_lesson(status="completed")
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)

    detail = {"topic": "Photosynthesis", "subject": "Biology", "learning_level": "beginner", "plan": {}, "lesson_state": {}}

    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        await hub._maybe_start_initial_teaching(socket, lesson, detail, {"last_sequence": 0}, 0)

    assert qwen.prompt_texts == []


@pytest.mark.asyncio
async def test_viewport_full_is_telemetry_only_and_never_clears() -> None:
    lesson_id = await _create_lesson()
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        lesson.last_board_sequence = 4
        await db.commit()

    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)
    report = json.dumps(
        {
            "type": CLIENT_BOARD_VIEWPORT_FULL,
            "sequence": 4,
            "coverage": 0.91,
            "scale": 2.0,
            "visible_rect": {"x": 0, "y": 0, "w": 1, "h": 1},
            "offset": {"x": 0, "y": 0},
        }
    )

    await hub._handle_client_text(socket, lesson_id, report)
    assert not [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]
    assert qwen.prompt_texts == []
    assert socket.last_viewport_report_sequence == 4

    # Duplicate/stale reports are latched out and still cannot clear anything.
    await hub._handle_client_text(socket, lesson_id, report)
    stale = json.loads(report)
    stale.update(sequence=3, coverage=0.95)
    await hub._handle_client_text(socket, lesson_id, json.dumps(stale))
    assert not [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]
    assert qwen.prompt_texts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "layout_mode",
    [
        None,
        "",
        "desktop",
        "DESKTOP",
        "desktop_mobile",
        "mobile",
        "compact_portrait",
        "narrow",
    ],
)
async def test_viewport_full_never_trusts_client_layout_mode(layout_mode: str | None) -> None:
    """Viewport telemetry is advisory for every claimed layout, including none."""
    lesson_id = await _create_lesson()
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        lesson.last_board_sequence = 4
        await db.commit()

    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    payload: dict[str, Any] = {
        "type": CLIENT_BOARD_VIEWPORT_FULL,
        "sequence": 4,
        "coverage": 1.0,
        "scale": 2.0,
        "content_extent": 1.0,
        "reason": "scroll_bottom",
        "visible_rect": {"x": 0, "y": 0, "w": 1, "h": 1},
        "offset": {"x": 0, "y": 0},
    }
    if layout_mode is not None:
        payload["layout_mode"] = layout_mode
    report = json.dumps(payload)
    await hub._handle_client_text(socket, lesson_id, report)

    assert not [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]
    assert qwen.prompt_texts == []
    assert socket.last_viewport_report_sequence == 4
    assert socket.last_viewport_cleared_sequence == -1

    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        assert lesson.last_board_sequence == 4
        from sqlalchemy import func, select

        from app.db.models import LessonBoardEvent

        clear_count = (
            await db.execute(
                select(func.count())
                .select_from(LessonBoardEvent)
                .where(LessonBoardEvent.lesson_id == lesson_id)
                .where(LessonBoardEvent.type == "clear")
            )
        ).scalar_one()
        assert clear_count == 0


@pytest.mark.asyncio
async def test_invalid_viewport_full_report_is_rejected_without_clear() -> None:
    """Malformed telemetry cannot influence board state or the tutor."""
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    for coverage in (-0.1, 1.4, "bad"):
        await hub._handle_client_text(
            socket,
            lesson_id,
            json.dumps(
                {
                    "type": CLIENT_BOARD_VIEWPORT_FULL,
                    "sequence": 4,
                    "coverage": coverage,
                    "scale": 1.0,
                    "layout_mode": "desktop",
                }
            ),
        )

    assert socket.last_viewport_report_sequence == -1
    assert qwen.prompt_texts == []
    assert not [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]


@pytest.mark.asyncio
async def test_manual_board_clear_allocates_fresh_page_once_without_nudging_tutor() -> None:
    from app.board.service import BoardService

    lesson_id = await _create_lesson()
    async with session_scope() as db:
        board = BoardService()
        await board.append_event(
            db, lesson_id, "write_text",
            {"text": "First line", "position": {"x": 0.05, "y": 0.1}, "size": {"w": 0.4, "h": 0.08}},
        )
        await board.append_event(
            db, lesson_id, "write_text",
            {"text": "Second line", "position": {"x": 0.05, "y": 0.25}, "size": {"w": 0.4, "h": 0.08}},
        )

    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-1",
        lease_id="lease-1",
        qwen=qwen,
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)
    ws.sent.clear()

    request = json.dumps({"type": CLIENT_BOARD_CLEAR, "sequence": 2})
    await hub._handle_client_text(socket, lesson_id, request)
    clears = [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]
    assert len(clears) == 1
    # Fresh page, not a destructive wipe: previous page stays in history.
    assert clears[0]["event"]["payload"]["page_transition"] is True
    assert clears[0]["event"]["payload"]["to_page"] == 1
    assert qwen.prompt_texts == []
    async with session_scope() as db:
        document = await BoardService().reconstruct_document(db, lesson_id)
    assert int(document["active_page"]) == 1
    assert len(document["elements"]) == 2

    # Duplicate and stale requests cannot allocate another page.
    await hub._handle_client_text(socket, lesson_id, request)
    await hub._handle_client_text(
        socket,
        lesson_id,
        json.dumps({"type": CLIENT_BOARD_CLEAR, "sequence": 1}),
    )
    later_clears = [
        m
        for m in ws.sent
        if m.get("type") == "board.event" and m["event"].get("type") == "clear"
    ]
    assert len(later_clears) == 1


@pytest.mark.asyncio
async def test_board_event_broadcast_to_live_socket() -> None:
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1")
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    event = {
        "event_id": "evt_1",
        "sequence": 1,
        "type": "draw_plan",
        "element_id": "el_1",
        "payload": {"protocol": "clasrum.drawing", "version": 1, "elements": []},
    }
    await hub.publish_board_event(lesson_id, event)

    assert len(ws.sent) == 1
    assert ws.sent[0]["type"] == "board.event"
    assert ws.sent[0]["event"]["sequence"] == 1
    assert socket.last_board_event_at > 0


@pytest.mark.asyncio
async def test_board_intent_tool_call_persists_and_broadcasts_draw_plan(monkeypatch) -> None:
    from app.board.service import BoardService

    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    board = BoardService()
    hub.set_board_service(board)  # also wires publisher
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    async def fake_director(_context):
        return {
            "protocol": "clasrum.drawing",
            "version": 1,
            "title": "Photosynthesis",
            "elements": [
                {
                    "id": "e1",
                    "kind": "text",
                    "geometry": {"text": "Photosynthesis", "position": {"x": 0.1, "y": 0.1}},
                    "stage": 1,
                    "duration_ms": 300,
                    "delay_ms": 0,
                },
                {
                    "id": "e2",
                    "kind": "rectangle",
                    "geometry": {"position": {"x": 0.2, "y": 0.2}, "size": {"w": 0.3, "h": 0.2}},
                    "stage": 1,
                    "duration_ms": 400,
                    "delay_ms": 0,
                },
            ],
            "stages": [{"stage": 1, "description": "intro", "element_ids": ["e1", "e2"], "pause_ms": 0}],
        }

    monkeypatch.setattr("app.board.intent_handler.call_board_director", fake_director)

    await hub._handle_qwen_tool_call(
        socket,
        lesson_id,
        {"call_id": "call_1", "name": "board_intent", "arguments": {"intent": "Draw lesson heading and a simple diagram", "focus": "new_content"}},
    )
    # The tool is acknowledged immediately; illustration generation finishes in
    # a background task before the board.event is broadcast.
    await hub.drain_draw_tasks(socket)

    board_msgs = [m for m in ws.sent if m.get("type") == "board.event"]
    assert board_msgs, f"no board.event broadcast: {ws.sent}"
    evt = board_msgs[0]["event"]
    assert evt["type"] == "draw_plan"
    assert evt["payload"]["title"] == "Photosynthesis"

    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson_id)
        assert any(e.type == "draw_plan" for e in events)


@pytest.mark.asyncio
async def test_reconnected_socket_inherits_startup_completed_board_flag() -> None:
    """Live bug 2026-12-12 15:58: a second socket in the same process hit
    the 'startup already satisfied' early return, which never set the new
    socket's per-socket board-ready flag. Auto-continue then skipped with
    startup_board_missing on every response and teaching stalled until
    the student spoke again."""
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    hub._startup_completed_lessons.add(lesson_id)
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-2", qwen=qwen)
    assert socket.startup_has_board_event is False

    detail = {"topic": "Photosynthesis", "subject": "Biology", "learning_level": "beginner", "plan": {}, "lesson_state": {}}
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        assert lesson is not None
        await hub._maybe_start_initial_teaching(socket, lesson, detail, {"last_sequence": 0}, 0)

    assert socket.startup_has_board_event is True
    assert hub._startup_board_ready(socket) is True


@pytest.mark.asyncio
async def test_duplicate_board_write_marks_board_ready() -> None:
    """A duplicate write_on_board (ok=true, no new event broadcast because
    the content is already persisted) must still mark the board ready."""
    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)
    gate = hub._response_gate(socket, "r1")
    assert gate is not None
    gate.calls["call_1"] = SimpleNamespace(
        call_id="call_1", name="write_on_board", settled=False, ok=None,
        replay=False, submitted=True, sequence=None,
    )

    await hub._on_tool_call_settled(socket, lesson_id, "r1", "call_1", ok=True, replay=False)

    assert socket.startup_has_board_event is True


_AUTHORED_PLAN = {
    "protocol": "clasrum.drawing",
    "version": 1,
    "title": "Cell diagram",
    "elements": [
        {"id": "box", "kind": "rectangle", "geometry": {"position": {"x": 0.1, "y": 0.1}, "size": {"w": 0.3, "h": 0.2}}},
        {"id": "lbl", "kind": "text", "geometry": {"text": "Cell", "position": {"x": 0.12, "y": 0.12}}},
        {"id": "arr", "kind": "arrow", "geometry": {"start": {"x": 0.4, "y": 0.2}, "end": {"x": 0.6, "y": 0.2}}},
    ],
}


@pytest.mark.asyncio
async def test_authored_plan_publishes_instantly_without_director(monkeypatch) -> None:
    """Client-instant diagram path: a model-authored structured plan in the
    illustrate_on_board call is validated + broadcast as draw_plan with NO
    Board Director (text model) round-trip."""
    from app.board.service import BoardService

    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    hub.set_board_service(BoardService())
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)

    async def _boom(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("Board Director must not be called for authored plans")

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", _boom)
    monkeypatch.setattr("app.board.intent_handler.call_board_director", _boom)
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    ack = await hub._fast_ack_visual_tool(
        socket,
        lesson_id,
        "illustrate_on_board",
        json.dumps({"visual_brief": "Diagram of a cell", "plan": _AUTHORED_PLAN}),
    )
    assert ack and ack.get("ok") is True and ack.get("accepted") is True
    await hub.drain_draw_tasks(socket)

    board_msgs = [m for m in ws.sent if m.get("type") == "board.event"]
    draw_plans = [m for m in board_msgs if (m.get("event") or {}).get("type") == "draw_plan"]
    assert draw_plans, f"no draw_plan broadcast: {[m.get('type') for m in ws.sent]}"
    plan = draw_plans[0]["event"]["payload"]
    assert plan.get("complete") is True
    assert {e.get("id") for e in plan.get("elements", [])} == {"box", "lbl", "arr"}


@pytest.mark.asyncio
async def test_invalid_authored_plan_falls_back_to_director(monkeypatch) -> None:
    """An invalid inline plan must not break illustrating: fall back to the
    existing brief -> Board Director generation path."""
    from app.board.intent_handler import IntentHandlingError

    from app.board.service import BoardService

    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()
    hub.set_board_service(BoardService())
    ws = FakeWs()
    qwen = FakeQwen()
    socket = LessonSocket(websocket=ws, lesson_id=lesson_id, student_id="student-1", lease_id="lease-1", qwen=qwen)
    calls: list[int] = []

    async def _spy(*args, **kwargs):
        calls.append(1)
        raise IntentHandlingError("director unavailable in test", code="director_failed", retryable=True)

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", _spy)
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)

    ack = await hub._fast_ack_visual_tool(
        socket,
        lesson_id,
        "illustrate_on_board",
        json.dumps({"visual_brief": "Diagram of a cell", "plan": {"bogus": True}}),
    )
    assert ack and ack.get("ok") is True and ack.get("accepted") is True
    await hub.drain_draw_tasks(socket)
    assert calls, "invalid plan must fall back to the director path"
    assert not [m for m in ws.sent if m.get("type") == "board.event" and (m.get("event") or {}).get("type") == "draw_plan"]


@pytest.mark.asyncio
async def test_auto_continue_safety_valve_after_startup_nudges_exhausted() -> None:
    """If startup recovery exhausted its nudges without a board event,
    auto-continue must proceed instead of skipping forever."""
    from app.realtime.hub import ResponseLifecycle

    lesson_id = await _create_lesson()
    hub = LessonRealtimeHub()

    def _make_socket(nudges: int) -> tuple[LessonSocket, FakeQwen]:
        qwen = FakeQwen()
        socket = LessonSocket(
            websocket=FakeWs(), lesson_id=lesson_id, student_id="student-1",
            lease_id="lease-1", qwen=qwen,
        )
        socket.startup_nudge_count = nudges
        socket.startup_has_board_tool_call = True  # teaching-ready for the continuation guard
        socket.tutor_turn_id = "tutor_turn_test"
        return socket, qwen

    lifecycle = ResponseLifecycle(response_id="r1", created_at=0.0, has_audio=True)

    socket_stalled, qwen_stalled = _make_socket(nudges=0)
    await hub._maybe_auto_continue(socket_stalled, lesson_id, "r1", "completed", lifecycle)
    assert qwen_stalled.response_creates == 0

    socket_ok, qwen_ok = _make_socket(nudges=3)
    await hub._maybe_auto_continue(socket_ok, lesson_id, "r1", "completed", lifecycle)
    assert qwen_ok.response_creates >= 1
