"""Attached-image delivery to the realtime model + lesson-mode backfill.

Verified protocol (Alibaba Qwen-Omni-Realtime docs + live probe): images go
through input_image_buffer.append (raw base64 JPEG), at least one audio
append must precede the first image, and the image buffer commits together
with the audio buffer. A Semantic-VAD commit of a silence-only buffer is
rejected ("no accepted speech"), so lesson-start delivery switches to
manual turn detection for the commit and stays manual for the session
(the provider rejects VAD restore after audio append).
"""
from __future__ import annotations

import asyncio
import base64
import io
import json

import pytest

from app.realtime.hub import LessonRealtimeHub, LessonSocket


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


class FakeQwen:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.calls: list[tuple] = []

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        return None

    async def append_audio(self, payload_b64: str) -> None:
        self.calls.append(("append_audio", len(payload_b64)))

    async def append_image(self, payload_b64: str) -> None:
        self.calls.append(("append_image", len(payload_b64)))

    async def update_turn_detection(self, turn_detection) -> None:
        self.calls.append(("update_td", turn_detection))
        self.queue.put_nowait(
            {"type": "session.updated", "session": {"turn_detection": turn_detection}}
        )

    async def commit_audio(self) -> None:
        self.calls.append(("commit",))
        self.queue.put_nowait({"type": "input_audio_buffer.committed"})

    async def clear_audio(self) -> None:
        self.calls.append(("clear",))

    async def create_response(self) -> None:
        self.calls.append(("create",))

    async def cancel_response(self) -> None:
        return None

    async def function_call_output(
        self, call_id: str, output: str, *, continue_response: bool = False
    ) -> None:
        return None

    async def prompt_text(self, text: str) -> None:
        self.calls.append(("prompt", text[:40]))

    async def iterate(self):
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        await self.queue.put(None)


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


def _png_data_url() -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), "red").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def test_transcode_png_to_bounded_jpeg() -> None:
    payload = LessonRealtimeHub._transcode_image_data_url(_png_data_url())
    assert payload is not None
    raw = base64.b64decode(payload)
    assert raw[:2] == b"\xff\xd8", "must be JPEG"
    assert len(raw) <= 190_000


def test_extract_attached_images_from_metadata() -> None:
    hub = LessonRealtimeHub()
    assert hub._extract_attached_images({"attached_images": ["data:image/jpeg;base64,AA"]}) == [
        "data:image/jpeg;base64,AA"
    ]
    assert hub._extract_attached_images({"attached_images": "nope"}) == []
    assert hub._extract_attached_images(None) == []
    assert hub._extract_attached_images({"attached_images": [42, "data:image/png;base64,AA"]}) == [
        "data:image/png;base64,AA"
    ]


@pytest.mark.asyncio
async def test_lesson_start_delivery_manual_commit_stays_manual() -> None:
    """Delivery commits in manual mode and does NOT restore VAD afterwards:
    the provider rejects silence_duration_ms changes after audio append
    (verified live), so the session stays manual and the hub records the
    actual negotiated mode."""
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.turn_detection_server_vad = True
    socket.pending_images = [_png_data_url()]
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    try:
        await asyncio.wait_for(hub._deliver_attached_images(socket), timeout=5)
    finally:
        qwen.queue.put_nowait(None)
        await asyncio.wait_for(task, timeout=3)
    kinds = [c[0] for c in qwen.calls]
    assert kinds[0] == "update_td" and qwen.calls[0][1] is None, "switch to manual first"
    assert "append_audio" in kinds and "append_image" in kinds and "commit" in kinds
    assert kinds.index("append_audio") < kinds.index("append_image") < kinds.index("commit")
    assert kinds.count("update_td") == 1, "no VAD restore attempt after audio append"
    assert socket.images_delivered is True
    assert socket.pending_images == []
    assert hub._server_vad_enabled(socket) is False, "actual negotiated mode is manual"
    assert socket.turn_detection_negotiated is False


@pytest.mark.asyncio
async def test_turn_detection_rejection_suppressed_and_fails_fast() -> None:
    """A provider rejection of a turn_detection change must not be
    forwarded to the student as qwen_unavailable, and the waiting
    _set_turn_detection caller must return False promptly (not after
    the 8s ack timeout) with the negotiated mode unchanged."""

    class RejectingQwen(FakeQwen):
        async def update_turn_detection(self, turn_detection) -> None:
            self.calls.append(("update_td", turn_detection))
            self.queue.put_nowait({
                "type": "error",
                "error": {
                    "type": "invalid_request_error",
                    "message": "turn_detection.silence_duration_ms cannot change after audio append",
                },
            })

    hub = LessonRealtimeHub()
    qwen = RejectingQwen()
    socket = _socket(qwen)
    socket.turn_detection_negotiated = True
    task = asyncio.create_task(hub._qwen_loop(socket, "lesson-1"))
    try:
        ok = await asyncio.wait_for(
            hub._set_turn_detection(socket, enabled=True), timeout=3
        )
        # Assert before teardown: closing the fake stream legitimately
        # ends the loop with a disconnect notice, which is unrelated.
        sent_types = [m.get("type") for m in socket.websocket.sent]
        assert "error" not in sent_types, "rejection must never reach the student"
    finally:
        qwen.queue.put_nowait(None)
        await asyncio.wait_for(task, timeout=3)
    assert ok is False
    assert socket.turn_detection_negotiated is True, "actual mode unchanged on rejection"
    assert hub._server_vad_enabled(socket) is True


@pytest.mark.asyncio
async def test_first_student_turn_fallback_appends_image_after_audio() -> None:
    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = _socket(qwen)
    socket.pending_images = [_png_data_url()]
    socket.mic_unlocked = True
    socket.audio_turn_active = True

    class _Ws(FakeWs):
        def __init__(self):
            super().__init__()
            self._msgs = [{"type": "websocket.receive", "bytes": b"\x01\x00" * 320}]

        async def receive(self):
            if self._msgs:
                return self._msgs.pop(0)
            raise asyncio.CancelledError()

    socket.websocket = _Ws()  # type: ignore[assignment]
    try:
        await hub._client_loop(socket, "lesson-1")
    except asyncio.CancelledError:
        pass
    kinds = [c[0] for c in qwen.calls]
    assert kinds[:2] == ["append_audio", "append_image"]
    assert socket.images_delivered is True
    assert socket.pending_images == []


def test_lesson_mode_backfill_logic(tmp_path) -> None:
    """Migration 0005: general_chat live lessons -> topic_learning; genuine
    MiniGPT general chats (conversation_kind=mini_gpt) untouched."""
    import importlib.util

    import sqlalchemy as sa

    spec = importlib.util.spec_from_file_location(
        "migration_0005", "alembic/versions/0005_fix_lesson_mode.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    engine = sa.create_engine(f"sqlite:///{tmp_path}/test.db")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE lessons (id VARCHAR PRIMARY KEY, mode VARCHAR NOT NULL, "
                "session_metadata TEXT)"
            )
        )
        rows = [
            ("live-1", "general_chat", "{}"),
            ("live-2", "general_chat", json.dumps({"current_concept_title": "X"})),
            ("chat-1", "general_chat", json.dumps({"conversation_kind": "mini_gpt", "conversation_mode": "general_chat"})),
            ("chat-2", "topic_learning", json.dumps({"conversation_kind": "mini_gpt"})),
        ]
        for lesson_id, mode, meta in rows:
            conn.execute(
                sa.text("INSERT INTO lessons (id, mode, session_metadata) VALUES (:i,:m,:s)"),
                {"i": lesson_id, "m": mode, "s": meta},
            )
        updated = module._backfill(conn)
        assert updated == 2
        result = dict(conn.execute(sa.text("SELECT id, mode FROM lessons")).fetchall())
    assert result == {
        "live-1": "topic_learning",
        "live-2": "topic_learning",
        "chat-1": "general_chat",
        "chat-2": "topic_learning",
    }
    assert module._is_mini_gpt('{"conversation_kind": "mini_gpt"}') is True
    assert module._is_mini_gpt({}) is False
    assert module._is_mini_gpt(None) is False
