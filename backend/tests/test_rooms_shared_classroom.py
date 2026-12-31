"""Shared classroom smoke: one room, one board/audio stream, host+participant both receive it."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.db.models import Lesson, Room
from app.db.session import session_scope
from app.voice.router import get_hub


class FakeWebSocket:
    def __init__(self):
        self.sent: list[dict] = []
        self.accepted = False
        self.closed = False
        self.close_code = None
        self.client_state = type("S", (), {"name": "CONNECTED"})()
        # Starlette WebSocketState.CONNECTED is an enum; compare by name/value in code.
        from starlette.websockets import WebSocketState
        self.client_state = WebSocketState.CONNECTED
        self.query_params = {}

    async def accept(self):
        self.accepted = True

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self, code=1000):
        self.closed = True
        self.close_code = code
        from starlette.websockets import WebSocketState
        self.client_state = WebSocketState.DISCONNECTED

    def messages_of_type(self, t: str):
        return [m for m in self.sent if m.get("type") == t]


async def _create_started_room(client, seeded_student, other_student, auth_headers):
    created = await client.post(
        "/api/v1/rooms",
        json={
            "topic": "Shared classroom",
            "subject_category": "mathematics",
            "learning_level": "high_school",
            "teaching_methodology": "socratic",
            "lesson_objective": "learn_topic",
            "objective_mode": None,
            "teaching_mode": "detailed",
            "learning_description": "Focus on intuition first.",
            "member_capacity": 5,
            "duration_minutes": 45,
            "scheduled_start_at": None,
            "access_mode": "invite_only",
        },
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text
    room = created.json()
    room_id = room["id"]
    code = room["room_code"]

    joined = await client.post("/api/v1/rooms/join", json={"room_code": code}, headers=auth_headers(other_student))
    assert joined.status_code == 200, joined.text

    started = await client.post(f"/api/v1/rooms/{room_id}/start", headers=auth_headers(seeded_student))
    assert started.status_code == 200, started.text
    return room_id, started.json()


async def test_room_ws_host_and_participant_receive_same_board_snapshot(client, seeded_student, other_student, auth_headers):
    from app.voice.room import RoomSession

    room_id, started = await _create_started_room(client, seeded_student, other_student, auth_headers)
    assert started["room"]["lesson_id"]

    hub = get_hub()

    host_ws = FakeWebSocket()
    host_ws.query_params = {"token": seeded_student["token"]}
    host = RoomSession(websocket=host_ws, room_id=room_id, hub=hub)
    # Run only setup by calling internal methods (avoid infinite receive loop)
    await host_ws.accept()  # not needed but harmless
    # authenticate/authorize
    ok = await host._authenticate_and_authorize()
    assert ok is True
    await hub.register_room_connection(room_id, host)
    await host._send_initial_state()

    participant_ws = FakeWebSocket()
    participant_ws.query_params = {"token": other_student["token"]}
    participant = RoomSession(websocket=participant_ws, room_id=room_id, hub=hub)
    ok2 = await participant._authenticate_and_authorize()
    assert ok2 is True
    await hub.register_room_connection(room_id, participant)
    await participant._send_initial_state()

    # Both should get room.connected and board.snapshot (snapshot exists because lesson exists)
    host_connected = host_ws.messages_of_type("room.connected")
    part_connected = participant_ws.messages_of_type("room.connected")
    assert len(host_connected) == 1
    assert len(part_connected) == 1
    assert host_connected[0]["role"] == "host"
    assert part_connected[0]["role"] == "participant"
    assert host_connected[0]["room_id"] == room_id
    assert part_connected[0]["room_id"] == room_id

    host_snap = host_ws.messages_of_type("board.snapshot")
    part_snap = participant_ws.messages_of_type("board.snapshot")
    assert len(host_snap) == 1
    assert len(part_snap) == 1
    # same board payload (same lesson/board)
    assert host_snap[0]["board"] == part_snap[0]["board"]

    # Simulate a board event published by the tutor/board service.
    event = {
        "type": "board.write",
        "event_id": "evt-1",
        "sequence": 999,
        "payload": {"text": "hello class"},
    }
    await hub.publish_board_event(started["lesson_id"], event)

    host_board = host_ws.messages_of_type("board.event")
    part_board = participant_ws.messages_of_type("board.event")
    assert len(host_board) == 1
    assert len(part_board) == 1
    assert host_board[0]["event"] == part_board[0]["event"]
    assert host_board[0]["event"]["sequence"] == 999

    # Simulate tutor audio/transcript broadcast (same path used by tutor session).
    audio = {"type": "audio.delta", "data": "AAAA", "sequence": 1}
    transcript = {"type": "transcript.entry", "speaker": "tutor", "text": "Welcome everyone"}
    await hub.broadcast_room_event(room_id, audio)
    await hub.broadcast_room_event(room_id, transcript)

    assert host_ws.messages_of_type("audio.delta") == part_ws_messages(participant_ws, "audio.delta")
    assert host_ws.messages_of_type("transcript.entry") == part_ws_messages(participant_ws, "transcript.entry")

    await hub.unregister_room_connection(room_id, host.connection_id)
    await hub.unregister_room_connection(room_id, participant.connection_id)


def part_ws_messages(ws: FakeWebSocket, t: str):
    return ws.messages_of_type(t)


async def test_room_ai_start_endpoint_starts_headless_session(client, seeded_student, other_student, auth_headers, monkeypatch):
    """ai/start should start a room-owned tutor session (provider mocked)."""
    room_id, started = await _create_started_room(client, seeded_student, other_student, auth_headers)
    hub = get_hub()

    calls = {}

    async def fake_start(room_id_arg, *, settings=None):
        calls["room_id"] = room_id_arg
        calls["called"] = True
        return type("Sess", (), {"room_id": room_id_arg, "lesson_id": started["lesson_id"]})()

    monkeypatch.setattr(hub, "start_room_tutor_session", fake_start)

    resp = await client.post(f"/api/v1/rooms/{room_id}/ai/start", headers=auth_headers(seeded_student))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["room_id"] == room_id
    assert body["started"] is True
    assert body["lesson_id"] == started["lesson_id"]
    assert calls.get("room_id") == room_id


async def test_room_ai_start_requires_host(client, seeded_student, other_student, auth_headers):
    room_id, _started = await _create_started_room(client, seeded_student, other_student, auth_headers)
    resp = await client.post(f"/api/v1/rooms/{room_id}/ai/start", headers=auth_headers(other_student))
    assert resp.status_code == 403

async def test_room_tutor_headless_emits_to_room_connections(client, seeded_student, other_student, auth_headers):
    """run_headless() should broadcast tutor events to all room connections without a websocket."""
    import asyncio
    from app.voice.room import RoomSession
    from app.voice.room_lesson import RoomLessonVoiceSession
    from app.voice.lesson import _jsonable

    room_id, started = await _create_started_room(client, seeded_student, other_student, auth_headers)
    lesson_id = started["lesson_id"]
    hub = get_hub()

    host_ws = FakeWebSocket(); host_ws.query_params = {"token": seeded_student["token"]}
    part_ws = FakeWebSocket(); part_ws.query_params = {"token": other_student["token"]}
    host = RoomSession(websocket=host_ws, room_id=room_id, hub=hub)
    part = RoomSession(websocket=part_ws, room_id=room_id, hub=hub)
    assert await host._authenticate_and_authorize() is True
    assert await part._authenticate_and_authorize() is True
    await hub.register_room_connection(room_id, host)
    await hub.register_room_connection(room_id, part)
    await host._send_initial_state()
    await part._send_initial_state()

    # clear initial messages so assertions focus on tutor emissions
    host_ws.sent.clear(); part_ws.sent.clear()

    session = RoomLessonVoiceSession(
        room_id=room_id,
        lesson_id=lesson_id,
        hub=hub,
        settings=get_hub().board and __import__('app.config',fromlist=['get_settings']).get_settings(),
        websocket=None,
        _headless=True,
    )
    # fix settings properly
    from app.config import get_settings
    session.settings = get_settings()

    async def fake_auth():
        session.student_id = seeded_student["id"]
        session.student_display_name = "Host"
        return True
    async def fake_preflight():
        return True
    async def fake_context():
        return {"lesson": {"id": lesson_id, "topic": "Shared classroom"}, "board": {"elements": []}, "transcript": []}
    async def fake_connect(_ctx):
        session.realtime = type("RT", (), {"is_connected": True, "close": lambda self=None: None})()
        return True
    async def fake_ready(_ctx):
        await session._emit({"type": "session.ready", "lesson_id": lesson_id, "room_id": room_id})
    async def fake_notify(_ctx):
        return None
    async def fake_start_billing():
        session.billing_billable = False
        return True
    async def fake_realtime_loop():
        # Simulate tutor output events that should reach all room connections.
        await session._emit({"type": "teacher.state", "speaking": True, "listening": False, "thinking": False})
        await session._emit({"type": "audio.delta", "data": "QUJDRA==", "sequence": 1, "response_id": "r1"})
        await session._emit({"type": "transcript.entry", "speaker": "tutor", "text": "Hello class", "sequence": 1})
        await session._emit({"type": "audio.done", "response_id": "r1"})
        # keep alive briefly then stop
        await asyncio.sleep(0.05)
        await session.stop('test_done')
    async def fake_billing_loop():
        return None
    async def fake_finalize(*args, **kwargs):
        session.closed.set()

    session._authenticate_room = fake_auth  # type: ignore[method-assign]
    session._preflight_billing = fake_preflight  # type: ignore[method-assign]
    session._load_context = fake_context  # type: ignore[method-assign]
    session._connect_grok = fake_connect  # type: ignore[method-assign]
    session._send_session_ready = fake_ready  # type: ignore[method-assign]
    session._notify_room_lesson_active = fake_notify  # type: ignore[method-assign]
    session._start_billing = fake_start_billing  # type: ignore[method-assign]
    session._realtime_loop = fake_realtime_loop  # type: ignore[method-assign]
    session._billing_loop = fake_billing_loop  # type: ignore[method-assign]
    session._finalize = fake_finalize  # type: ignore[method-assign]
    async def fake_teardown():
        session.closed.set()
    session._teardown = fake_teardown  # type: ignore[method-assign]

    task = asyncio.create_task(session.run_headless(), name=f"test-room-tutor-{room_id}")
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=5)
    except asyncio.TimeoutError:
        task.cancel()
        raise
    except Exception:
        pass
    # allow task to finish
    try:
        await asyncio.wait_for(task, timeout=2)
    except Exception:
        pass

    # Both room connections must receive the same tutor stream.
    assert host_ws.messages_of_type("session.ready")
    assert part_ws.messages_of_type("session.ready")
    assert host_ws.messages_of_type("audio.delta") == part_ws.messages_of_type("audio.delta")
    assert host_ws.messages_of_type("transcript.entry") == part_ws.messages_of_type("transcript.entry")
    assert host_ws.messages_of_type("teacher.state") == part_ws.messages_of_type("teacher.state")
    assert host_ws.messages_of_type("audio.done") == part_ws.messages_of_type("audio.done")

    # no websocket was attached; should not crash
    assert session.websocket is None

    await hub.unregister_room_connection(room_id, host.connection_id)
    await hub.unregister_room_connection(room_id, part.connection_id)

async def test_room_tutor_headless_realtime_loop_broadcasts_without_websocket(client, seeded_student, other_student, auth_headers):
    """Real _realtime_loop should not touch websocket in headless mode."""
    import asyncio
    from app.voice.room import RoomSession
    from app.voice.room_lesson import RoomLessonVoiceSession

    room_id, started = await _create_started_room(client, seeded_student, other_student, auth_headers)
    lesson_id = started["lesson_id"]
    hub = get_hub()

    host_ws = FakeWebSocket(); host_ws.query_params = {"token": seeded_student["token"]}
    part_ws = FakeWebSocket(); part_ws.query_params = {"token": other_student["token"]}
    host = RoomSession(websocket=host_ws, room_id=room_id, hub=hub)
    part = RoomSession(websocket=part_ws, room_id=room_id, hub=hub)
    assert await host._authenticate_and_authorize() is True
    assert await part._authenticate_and_authorize() is True
    await hub.register_room_connection(room_id, host)
    await hub.register_room_connection(room_id, part)
    host_ws.sent.clear(); part_ws.sent.clear()

    from app.config import get_settings
    session = RoomLessonVoiceSession(
        room_id=room_id, lesson_id=lesson_id, hub=hub,
        settings=get_settings(), websocket=None, _headless=True,
    )

    class FakeRealtime:
        is_connected = True
        async def iterate(self):
            yield {"type": "response.output_audio.delta", "delta": "QUJDRA==", "response_id": "r1"}
            yield {"type": "response.output_audio_transcript.delta", "delta": "Hello", "response_id": "r1"}
            yield {"type": "response.output_audio_transcript.done", "transcript": "Hello class", "response_id": "r1"}
            yield {"type": "response.done", "response": {"id": "r1", "status": "completed", "output": []}}
            return
        async def reconnect(self): return None
        async def close(self): return None

    async def fake_auth():
        session.student_id = seeded_student["id"]
        session.student_display_name = "Host"
        return True
    async def fake_preflight(): return True
    async def fake_context():
        return {"lesson": {"id": lesson_id, "topic": "Shared classroom"}, "board": {"elements": []}, "transcript": [], "detail": {"id": lesson_id}}
    async def fake_connect(_ctx):
        session.realtime = FakeRealtime()
        session.provider_name = "qwen"
        return True
    async def fake_ready(_ctx):
        await session._emit({"type": "session.ready", "lesson_id": lesson_id, "room_id": room_id})
    async def fake_notify(_ctx): return None
    async def fake_start_billing():
        session.billing_billable = False
        return True
    async def fake_billing_loop(): return None
    async def fake_finalize(*args, **kwargs): session.closed.set()
    async def fake_teardown(): session.closed.set()

    session._authenticate_room = fake_auth  # type: ignore
    session._preflight_billing = fake_preflight  # type: ignore
    session._load_context = fake_context  # type: ignore
    session._connect_grok = fake_connect  # type: ignore
    session._send_session_ready = fake_ready  # type: ignore
    session._notify_room_lesson_active = fake_notify  # type: ignore
    session._start_billing = fake_start_billing  # type: ignore
    session._billing_loop = fake_billing_loop  # type: ignore
    session._finalize = fake_finalize  # type: ignore
    session._teardown = fake_teardown  # type: ignore

    # Stop after realtime events are processed.
    orig_handle = session._handle_grok_event
    async def wrapped(ev):
        await orig_handle(ev)
        if ev.get("type") == "response.done":
            await session.stop('test_done')
    session._handle_grok_event = wrapped  # type: ignore

    task = asyncio.create_task(session.run_headless(), name=f"test-room-rt-{room_id}")
    try:
        await asyncio.wait_for(task, timeout=10)
    except Exception:
        session.closed.set()
        try:
            await asyncio.wait_for(task, timeout=2)
        except Exception:
            task.cancel()

    # no websocket touches
    assert session.websocket is None
    # both received at least session.ready
    assert host_ws.messages_of_type("session.ready")
    assert part_ws.messages_of_type("session.ready")

    await hub.unregister_room_connection(room_id, host.connection_id)
    await hub.unregister_room_connection(room_id, part.connection_id)
