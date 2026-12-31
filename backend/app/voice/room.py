"""Unified WebSocket for a live classroom room.

Both host and participants connect here: one room, one board, one event stream.
Roles differ only by authorization (host can end/force-release; participants
request speaking lease). The host's AI tutor session (when running) broadcasts
audio/board/transcript into the same room channel.

This replaces the old participant-only room socket while keeping the message
protocol backward-compatible for participants.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import WebSocket
from sqlalchemy import func, select
from starlette.websockets import WebSocketState

from app.core import errors
from app.core.deps import resolve_student
from app.db.base import utcnow
from app.db.constants import RoomMemberRole, RoomMemberStatus, RoomStatus
from app.db.models import Lesson, Room, RoomMember
from app.db.session import session_scope
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor

logger = logging.getLogger(__name__)


def _jsonable(value: Any) -> Any:
    from fastapi.encoders import jsonable_encoder
    return jsonable_encoder(value)

CLOSE_FORBIDDEN = 4003
CLOSE_ROOM_ENDED = 4004


async def _send_json(websocket: WebSocket, payload: dict[str, Any]) -> None:
    state = getattr(websocket, "client_state", WebSocketState.CONNECTED)
    if state != WebSocketState.CONNECTED:
        return
    try:
        await websocket.send_json(payload)
    except Exception:
        logger.debug("room ws send failed type=%s", payload.get("type"), exc_info=True)


class RoomSession:
    """A single room WebSocket connection (host or participant)."""

    def __init__(self, websocket: WebSocket, room_id: str, hub: Any) -> None:
        self.websocket = websocket
        self.room_id = room_id
        self.hub = hub
        self.connection_id = uuid.uuid4().hex
        self.student_id = ""
        self.display_name = ""
        self.role: str = RoomMemberRole.PARTICIPANT
        self.lesson_id: str | None = None
        self.closed = False

    @property
    def is_host(self) -> bool:
        return self.role == RoomMemberRole.HOST

    async def send_json(self, payload: dict[str, Any]) -> None:
        await _send_json(self.websocket, payload)

    async def close(self, *, reason: str = "room_ended") -> None:
        self.closed = True
        try:
            await _send_json(self.websocket, {"type": "room.ended", "room_id": self.room_id, "reason": reason})
        except Exception:
            pass
        try:
            await self.websocket.close(code=CLOSE_ROOM_ENDED)
        except Exception:
            pass

    async def _authenticate_and_authorize(self) -> bool:
        token = self.websocket.query_params.get("token")
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError as exc:
                await _send_json(self.websocket, {"type": "error", "code": exc.code, "message": exc.message})
                await self.websocket.close(code=CLOSE_FORBIDDEN)
                return False

            room = await db.get(Room, self.room_id)
            if room is None:
                await _send_json(self.websocket, {"type": "error", "code": "not_found", "message": "Room not found"})
                await self.websocket.close(code=CLOSE_FORBIDDEN)
                return False

            is_host = room.host_student_id == student.id
            member = (
                await db.execute(
                    select(RoomMember).where(
                        RoomMember.room_id == self.room_id,
                        RoomMember.student_id == student.id,
                    )
                )
            ).scalar_one_or_none()

            if is_host:
                if member is None:
                    member = RoomMember(
                        room_id=room.id,
                        student_id=student.id,
                        role=RoomMemberRole.HOST,
                        status=RoomMemberStatus.ONLINE,
                        joined_at=utcnow(),
                        last_seen_at=utcnow(),
                    )
                    db.add(member)
                else:
                    member.role = RoomMemberRole.HOST
                    if member.status == RoomMemberStatus.LEFT:
                        member.status = RoomMemberStatus.JOINED
                        member.left_at = None
                    member.status = RoomMemberStatus.ONLINE
                    member.last_seen_at = utcnow()
                    db.add(member)
            else:
                if member is None or member.status not in {
                    RoomMemberStatus.JOINED,
                    RoomMemberStatus.ONLINE,
                    RoomMemberStatus.OFFLINE,
                }:
                    await _send_json(self.websocket, {"type": "error", "code": "forbidden", "message": "You are not a member of this room"})
                    await self.websocket.close(code=CLOSE_FORBIDDEN)
                    return False
                if room.status in {RoomStatus.CANCELLED, RoomStatus.COMPLETED}:
                    await _send_json(self.websocket, {"type": "error", "code": "conflict", "message": "This room is not active"})
                    await self.websocket.close(code=CLOSE_ROOM_ENDED)
                    return False
                member.status = RoomMemberStatus.ONLINE
                member.last_seen_at = utcnow()
                member.left_at = None
                db.add(member)

            await db.flush()

            self.student_id = student.id
            self.display_name = str(getattr(student, "display_name", "") or "")
            self.role = RoomMemberRole.HOST if is_host else RoomMemberRole.PARTICIPANT
            self.lesson_id = room.lesson_id
        return True

    async def _refresh_lesson_id(self) -> str | None:
        if self.lesson_id:
            return self.lesson_id
        async with session_scope() as db:
            room = await db.get(Room, self.room_id)
            if room is not None and room.lesson_id:
                self.lesson_id = room.lesson_id
        return self.lesson_id

    async def _room_state_payload(self) -> dict[str, Any]:
        async with session_scope() as db:
            room = await db.get(Room, self.room_id)
            if room is None:
                return {"type": "room.state", "room_id": self.room_id, "room_status": None}
            self.lesson_id = room.lesson_id or self.lesson_id
            lesson = await db.get(Lesson, room.lesson_id) if room.lesson_id else None
            member_count = (
                await db.execute(
                    select(func.count(RoomMember.id)).where(
                        RoomMember.room_id == room.id,
                        RoomMember.status.in_([RoomMemberStatus.JOINED, RoomMemberStatus.ONLINE, RoomMemberStatus.OFFLINE]),
                    )
                )
            ).scalar_one()
            lesson_state = None
            if lesson is not None:
                lesson_state = {
                    "id": lesson.id,
                    "status": "active" if str(getattr(lesson, "status", "")) in {"live", "active", "ready"} else str(getattr(lesson, "status", "")),
                    "topic": lesson.topic,
                    "title": lesson.topic,
                    "board_revision": lesson.board_revision,
                    "last_board_sequence": lesson.last_board_sequence,
                }
            return {
                "type": "room.state",
                "room_id": self.room_id,
                "room_status": room.status,
                "lesson_id": self.lesson_id,
                "participant_count": int(member_count or 0),
                "lesson_state": lesson_state,
            }

    async def _send_initial_state(self) -> None:
        async with session_scope() as db:
            room = await db.get(Room, self.room_id)
            if room is None:
                return
            self.lesson_id = room.lesson_id or self.lesson_id
            lesson = await db.get(Lesson, room.lesson_id) if room.lesson_id else None
            board = None
            transcript_cursor = 0
            lesson_state = None
            if lesson is not None:
                board = await get_board_snapshot(db, lesson, include_events=True)
                transcript_cursor = await get_transcript_cursor(db, lesson.id)
                lesson_state = {
                    "id": lesson.id,
                    "status": "active" if str(getattr(lesson, "status", "")) in {"live", "active", "ready"} else str(getattr(lesson, "status", "")),
                    "topic": lesson.topic,
                    "title": lesson.topic,
                    "board_revision": lesson.board_revision,
                    "last_board_sequence": lesson.last_board_sequence,
                }
            member_count = (
                await db.execute(
                    select(func.count(RoomMember.id)).where(
                        RoomMember.room_id == room.id,
                        RoomMember.status.in_([RoomMemberStatus.JOINED, RoomMemberStatus.ONLINE, RoomMemberStatus.OFFLINE]),
                    )
                )
            ).scalar_one()

        await _send_json(
            self.websocket,
            {
                "type": "room.connected",
                "room_id": self.room_id,
                "lesson_id": self.lesson_id,
                "role": self.role,
                "room_status": room.status if room else None,
                "participant_count": int(member_count or 0),
                "lesson_state": lesson_state,
                "transcript_cursor": transcript_cursor,
            },
        )
        if board is not None:
            await _send_json(self.websocket, {"type": "board.snapshot", "board": _jsonable(board)})

    async def _mark_offline(self) -> None:
        if not self.student_id:
            return
        try:
            async with session_scope() as db:
                member = (
                    await db.execute(
                        select(RoomMember).where(
                            RoomMember.room_id == self.room_id,
                            RoomMember.student_id == self.student_id,
                        )
                    )
                ).scalar_one_or_none()
                if member is not None and member.status != RoomMemberStatus.LEFT:
                    member.status = RoomMemberStatus.JOINED if member.role == RoomMemberRole.HOST else RoomMemberStatus.OFFLINE
                    member.last_seen_at = utcnow()
                    db.add(member)
                    await db.flush()
        except Exception:
            logger.debug("failed to mark room member offline room=%s student=%s", self.room_id, self.student_id, exc_info=True)

    async def _handle_board_request_snapshot(self) -> None:
        lesson_id = await self._refresh_lesson_id()
        if not lesson_id:
            return
        async with session_scope() as db:
            lesson = await db.get(Lesson, lesson_id)
            if lesson is None:
                return
            board = await get_board_snapshot(db, lesson, include_events=True)
        await _send_json(self.websocket, {"type": "board.snapshot", "board": _jsonable(board)})
        await _send_json(self.websocket, await self._room_state_payload())

    async def _handle_board_backfill(self, after: int) -> None:
        lesson_id = await self._refresh_lesson_id()
        if not lesson_id:
            return
        async with session_scope() as db:
            events = await self.hub.board.get_events(db, lesson_id, after_sequence=after)
        await _send_json(self.websocket, {
            "type": "board.events",
            "events": [e.to_envelope() for e in events],
            "from_sequence": after + 1,
            "to_sequence": events[-1].sequence if events else after,
        })

    async def run(self) -> None:
        await self.websocket.accept()
        try:
            if not await self._authenticate_and_authorize():
                return
            await self.hub.register_room_connection(self.room_id, self)
            await self._send_initial_state()
            await _send_json(self.websocket, self.hub._speaking_state(self.room_id))
            await self.hub.broadcast_room_event(self.room_id, {
                "type": "room.member_joined",
                "room_id": self.room_id,
                "student_id": self.student_id,
                "role": self.role,
                "display_name": self.display_name,
            })
            await self.hub.broadcast_room_event(self.room_id, await self._room_state_payload())
            while True:
                message = await self.websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if "text" in message and message["text"] is not None:
                    try:
                        payload = json.loads(message["text"])
                    except Exception:
                        continue
                    msg_type = str((payload or {}).get("type") or "")
                    if msg_type == "ping":
                        await _send_json(self.websocket, {"type": "pong"})
                    elif msg_type == "room.leave":
                        break
                    elif msg_type == "speaking.request":
                        ok, state = await self.hub.acquire_speaking(
                            room_id=self.room_id,
                            participant_id=self.student_id,
                            display_name=self.display_name or ("Host" if self.is_host else "Participant"),
                            connection_id=self.connection_id,
                        )
                        await _send_json(self.websocket, {"type": "room.speaking_granted" if ok else "room.speaking_denied", **({k:v for k,v in state.items() if k!='type'})})
                        if not ok:
                            await _send_json(self.websocket, state)
                    elif msg_type == "speaking.release":
                        lease_id = str((payload or {}).get("lease_id") or "")
                        await self.hub.release_speaking(room_id=self.room_id, participant_id=self.student_id, lease_id=lease_id or None)
                    elif msg_type == "speaking.renew":
                        lease_id = str((payload or {}).get("lease_id") or "")
                        ok = await self.hub.renew_speaking(room_id=self.room_id, participant_id=self.student_id, lease_id=lease_id)
                        if not ok:
                            await _send_json(self.websocket, {"type": "room.speaking_denied", "room_id": self.room_id, "reason": "expired", "message": "Microphone lease expired."})
                    elif msg_type == "speaking.force_release" and self.is_host:
                        await self.hub.force_release_speaking(room_id=self.room_id)
                    elif msg_type == "board.student_snapshot":
                        image = str((payload or {}).get("image_base64") or "")
                        if image:
                            await self.hub.submit_room_board_snapshot(
                                room_id=self.room_id,
                                participant_id=self.student_id,
                                display_name=self.display_name or "Participant",
                                image_base64=image,
                            )
                    elif msg_type == "board.student_op":
                        op = (payload or {}).get("operation")
                        if isinstance(op, dict):
                            ok, err = await self.hub.submit_room_board_student_op(
                                room_id=self.room_id,
                                participant_id=self.student_id,
                                display_name=self.display_name or "Participant",
                                operation=op,
                                author_role=self.role,
                            )
                            if not ok:
                                await _send_json(self.websocket, {"type": "error", "code": "board_op_rejected", "message": err or "Annotation could not be saved"})
                    elif msg_type == "board.request_snapshot":
                        await self._handle_board_request_snapshot()
                    elif msg_type == "board.backfill":
                        after = int((payload or {}).get("after_sequence") or 0)
                        await self._handle_board_backfill(after)
                    elif msg_type in {"session.interrupt", "session.end", "session.pause", "session.resume", "audio.start", "audio.stop", "mic.diag", "board.clear", "board.layout_context", "board.bounds_report"}:
                        tutor = self.hub.get_room_tutor_session(self.room_id)
                        if tutor is not None and self.is_host:
                            await tutor.enqueue({"type": "control", "payload": payload})
                        # Room path is independent: no fallback to 1:1 lesson WS session.
                    else:
                        # Forward unknown control messages to host-driven room tutor only.
                        tutor = self.hub.get_room_tutor_session(self.room_id)
                        if tutor is not None and self.is_host and msg_type:
                            await tutor.enqueue({"type": "control", "payload": payload})
                elif "bytes" in message and message["bytes"] is not None:
                    pcm_bytes = message["bytes"]
                    lease = await self.hub.current_speaking_lease_async(self.room_id)
                    # If this sender holds the speaking lease, forward as room-speaker audio.
                    if lease is not None and lease.participant_id == self.student_id and lease.connection_id == self.connection_id:
                        await self.hub.forward_room_audio(
                            room_id=self.room_id,
                            participant_id=self.student_id,
                            display_name=self.display_name or "Participant",
                            turn_id=lease.turn_id,
                            pcm_bytes=pcm_bytes,
                        )
                        continue
                    # Host (or room driver) audio goes to room tutor session as main mic input.
                    tutor = self.hub.get_room_tutor_session(self.room_id)
                    if tutor is not None and self.is_host:
                        try:
                            await tutor.enqueue({"type": "audio", "pcm": pcm_bytes})
                        except Exception:
                            pass
                        continue
                    # Room path is independent: no fallback to 1:1 lesson WS session.
        except Exception:
            if not isinstance(message, dict) or message.get("type") != "websocket.disconnect":
                logger.debug("room session ended room=%s conn=%s", self.room_id, self.connection_id, exc_info=True)
        finally:
            lease = None
            try:
                lease = await self.hub.current_speaking_lease_async(self.room_id)
            except Exception:
                pass
            if lease is not None and lease.participant_id == self.student_id and lease.connection_id == self.connection_id:
                try:
                    await self.hub.release_speaking(room_id=self.room_id, participant_id=self.student_id, lease_id=lease.lease_id)
                except Exception:
                    pass
            try:
                await self.hub.unregister_room_connection(self.room_id, self.connection_id)
            except Exception:
                pass
            await self._mark_offline()
            try:
                await self.hub.broadcast_room_event(self.room_id, {
                    "type": "room.member_left",
                    "room_id": self.room_id,
                    "student_id": self.student_id,
                    "role": self.role,
                    "display_name": self.display_name,
                })
            except Exception:
                pass


# Backward-compatible aliases
RoomParticipantSession = RoomSession
