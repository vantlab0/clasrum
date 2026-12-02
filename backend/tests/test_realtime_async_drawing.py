"""Realtime drawing must never block the tutor's speech (PHASE 1).

The drawing tool is acknowledged immediately, generation runs in a background
task, duplicate intents are coalesced and stale results are discarded.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.board.service import BoardService
from app.db.models import Lesson, User
from app.db.session import session_scope
from app.realtime.hub import LessonRealtimeHub, LessonSocket, ResponseLifecycle


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


class FakeQwen:
    def __init__(self) -> None:
        self.outputs: list[tuple[str, dict]] = []

    async def function_call_output(self, call_id: str, output: str) -> None:
        self.outputs.append((call_id, json.loads(output)))

    async def connect(self, **kwargs) -> None: ...
    async def append_audio(self, payload: str) -> None: ...
    async def commit_audio(self) -> None: ...
    async def create_response(self) -> None: ...
    async def cancel_response(self) -> None: ...
    async def prompt_text(self, text: str) -> None: ...
    async def iterate(self):
        while True:
            await asyncio.sleep(3600)
            yield {}

    async def aclose(self) -> None: ...


async def _lesson() -> str:
    async with session_scope() as db:
        user = await db.get(User, "student-async")
        if user is None:
            user = User(
                id="student-async",
                email="student-async@example.com",
                password_hash="x",
                display_name="Async Student",
            )
            db.add(user)
            await db.flush()
        lesson = Lesson(
            student_id=user.id,
            topic="Forces",
            subject="Physics",
            learning_level="beginner",
            duration_minutes=10,
            status="live",
        )
        db.add(lesson)
        await db.flush()
        return lesson.id


_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="10" y="10" width="80" height="40" fill="#2979FF"/>'
    '</svg>'
)


def _plan() -> dict:
    return {
        "protocol": "clasrum.drawing",
        "version": 1,
        "title": "Force diagram",
        "elements": [
            {
                "id": "block",
                "kind": "rectangle",
                "geometry": {"position": {"x": 0.25, "y": 0.4}, "size": {"w": 0.2, "h": 0.15}},
                "stage": 1,
                "duration_ms": 300,
            },
            {
                "id": "force",
                "kind": "arrow",
                "geometry": {"start": {"x": 0.45, "y": 0.48}, "end": {"x": 0.75, "y": 0.48}},
                "stage": 1,
                "duration_ms": 300,
                "animation": {"kind": "flow", "amplitude": 0.2, "period_ms": 2000, "phase_ms": 0},
            },
        ],
    }


def _call(call_id: str, intent: str = "Draw the forces on a block") -> dict:
    return {
        "call_id": call_id,
        "name": "create_board_visual",
        "response_id": "resp_async",
        "arguments": json.dumps(
            {
                "visual_type": "diagram",
                "instruction": intent,
                "complexity": "detailed",
                "context": {},
            }
        ),
    }


async def _setup():
    lesson_id = await _lesson()
    hub = LessonRealtimeHub()
    board = BoardService()
    hub.set_board_service(board)
    ws, qwen = FakeWs(), FakeQwen()
    socket = LessonSocket(
        websocket=ws,
        lesson_id=lesson_id,
        student_id="student-async",
        lease_id="lease-async",
        qwen=qwen,  # type: ignore[arg-type]
    )
    async with hub._lock:
        hub._sockets[lesson_id] = socket
        hub._all.setdefault(lesson_id, set()).add(socket)
    return hub, board, ws, qwen, socket


async def _drain(hub: LessonRealtimeHub, socket: LessonSocket) -> None:
    for _ in range(200):
        if not socket.draw_tasks:
            break
        await asyncio.sleep(0.01)
    await hub.drain_draw_tasks(socket)


@pytest.mark.asyncio
async def test_drawing_ack_precedes_generation(monkeypatch) -> None:
    hub, board, ws, qwen, socket = await _setup()
    gate = asyncio.Event()

    async def slow_director(context, brief, *, feedback=""):
        await gate.wait()
        return {"svg": _SVG}

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", slow_director)

    await hub._handle_qwen_tool_call(socket, socket.lesson_id, _call("c1"))
    # The tool result is already with Qwen while the text model is still busy.
    assert qwen.outputs and qwen.outputs[0][1]["accepted"] is True
    assert qwen.outputs[0][1]["async"] is True
    assert not [m for m in ws.sent if m.get("type") == "board.event"]
    assert socket.draw_tasks, "generation must be running in the background"

    gate.set()
    await _drain(hub, socket)
    events = [m for m in ws.sent if m.get("type") == "board.event"]
    assert len(events) == 1
    assert events[0]["event"]["type"] == "svg_illustration"
    payload = events[0]["event"]["payload"]
    assert payload["svg"].startswith("<svg")
    assert socket.last_board_director_error is None
    assert socket.startup_has_visual_event is True


@pytest.mark.asyncio
async def test_svg_tool_acknowledges_fast_and_publishes_svg_with_keywords(monkeypatch) -> None:
    """Realtime SVG tool follows Avelut-style fire-and-forget generation."""
    import app.board.intent_handler as ih

    hub, board, ws, qwen, socket = await _setup()
    gate = asyncio.Event()
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
        '<circle cx="400" cy="250" r="90" fill="#2979FF"/>'
        '<text x="360" y="250" font-size="20" fill="#FFD740">ATP</text></svg>'
    )

    async def slow_svg_director(context, brief, *, feedback=""):
        await gate.wait()
        return {"svg": svg, "keywords": ["ATP", "ADP", "energy transfer"]}

    monkeypatch.setattr(ih, "call_svg_director", slow_svg_director)

    event = {
        "call_id": "c_svg",
        "name": "request_svg_illustration",
        "response_id": "resp_async",
        "arguments": json.dumps({
            "visual_brief": "Realistic cross-section of a mitochondrion with labelled ATP synthase",
            "context": {},
        }),
    }
    await hub._handle_qwen_tool_call(socket, socket.lesson_id, event)
    ack = qwen.outputs[-1][1]
    assert ack["accepted"] is True and ack["async"] is True
    assert "relax" in ack["message"].lower()
    assert not [m for m in ws.sent if m.get("type") == "board.event"]

    gate.set()
    await _drain(hub, socket)
    events = [m for m in ws.sent if m.get("type") == "board.event"]
    types = [event["event"]["type"] for event in events]
    assert types == ["svg_illustration"]  # keywords are written by the realtime tutor


@pytest.mark.asyncio
async def test_duplicate_intent_is_coalesced(monkeypatch) -> None:
    hub, board, ws, qwen, socket = await _setup()
    gate = asyncio.Event()

    async def slow_director(context, brief, *, feedback=""):
        await gate.wait()
        return {"svg": _SVG}

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", slow_director)

    await hub._handle_qwen_tool_call(socket, socket.lesson_id, _call("c1"))
    await hub._handle_qwen_tool_call(socket, socket.lesson_id, _call("c2"))
    assert qwen.outputs[1][1]["duplicate"] is True
    assert len(socket.draw_tasks) == 1

    gate.set()
    await _drain(hub, socket)
    events = [m for m in ws.sent if m.get("type") == "board.event"]
    assert len(events) == 1, "one illustration per logical intent"


@pytest.mark.asyncio
async def test_stale_result_is_never_broadcast(monkeypatch) -> None:
    hub, board, ws, qwen, socket = await _setup()
    gate = asyncio.Event()

    async def slow_director(context, brief, *, feedback=""):
        await gate.wait()
        return {"svg": _SVG}

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", slow_director)

    await hub._handle_qwen_tool_call(socket, socket.lesson_id, _call("c1"))
    # Simulate a superseded turn: generation finishes after invalidation.
    socket.draw_generation += 1
    socket.inflight_draw_intents.clear()
    gate.set()
    await _drain(hub, socket)

    assert not [m for m in ws.sent if m.get("type") == "board.event"]
    transients = [m for m in ws.sent if m.get("type") == "drawing.lifecycle"]
    assert any(
        event.get("event", {}).get("type") == "drawing_cancelled"
        for event in transients
    ), "stale work must emit a cancellation signal"


@pytest.mark.asyncio
async def test_fast_ack_does_not_latch_tool_gate(monkeypatch) -> None:
    hub, board, ws, qwen, socket = await _setup()
    gate = asyncio.Event()

    async def slow_director(context, brief, *, feedback=""):
        await gate.wait()
        return {"svg": _SVG}

    monkeypatch.setattr("app.board.intent_handler.call_svg_director", slow_director)

    response_id = "resp_async"
    socket.active_response_id = response_id
    lifecycle = ResponseLifecycle(response_id=response_id, created_at=0.0)
    socket.response_lifecycles[response_id] = lifecycle
    await hub._handle_qwen_tool_call(socket, socket.lesson_id, _call("c1"))
    assert lifecycle.function_call_executed_ok is True
    gate.set()
    await _drain(hub, socket)
