"""Participant WebSocket for a live classroom room.

Participants receive shared tutor audio/board/transcript events broadcast by the
host's LessonVoiceSession. They do NOT connect to Grok, do NOT own billing, and
must NOT supersede the host lesson socket.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from starlette.websockets import WebSocketState

from app.core import errors
from app.core.deps import resolve_student
from app.db.base import utcnow
from app.db.constants import RoomMemberStatus, RoomStatus
from app.db.models import Lesson, Room, RoomMember, User
from app.db.session import session_scope
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor

logger = logging.getLogger(__name__)

CLOSE_FORBIDDEN = 4003
CLOSE_ROOM_ENDED = 4004


async def _send_json(websocket: WebSocket, payload: dict[str, Any]) -> None:
    state = getattr(websocket, "client_state", WebSocketState.CONNECTED)
    if state != WebSocketState.CONNECTED:
        return
    try:
        await websocket.send_json(payload)
    except Exception:
        logger.debug("room participant send failed type=%s", payload.get("type"), exc_info=True)


class RoomParticipantSession:
    def __init__(self, websocket: WebSocket, room_id: str, hub: Any) -> None:
        self.websocket = websocket
        self.room_id = room_id
        self.hub = hub
        self.connection_id = uuid.uuid4().hex
        self.student_id = ""
        self.display_name = ""
        self.lesson_id: str | None = None
        self.closed = False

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

            member = (
                await db.execute(
                    select(RoomMember).where(
                        RoomMember.room_id == self.room_id,
                        RoomMember.student_id == student.id,
                    )
                )
            ).scalar_one_or_none()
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
            self.lesson_id = room.lesson_id
        return True

    async def _send_initial_state(self) -> None:
        async with session_scope() as db:
            room = await db.get(Room, self.room_id)
            if room is None:
                return
            lesson = await db.get(Lesson, room.lesson_id) if room.lesson_id else None
            board = None
            transcript_cursor = 0
            lesson_state = None
            if lesson is not None:
                board = await get_board_snapshot(db, lesson, include_events=True)
                transcript_cursor = await get_transcript_cursor(db, lesson.id)
                lesson_state = {
                    "id": lesson.id,
                    "status": lesson.status,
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
                "role": "participant",
                "room_status": room.status if room else None,
                "participant_count": int(member_count or 0),
                "lesson_state": lesson_state,
                "transcript_cursor": transcript_cursor,
            },
        )
        if board is not None:
            await _send_json(self.websocket, {"type": "board.snapshot", "board": board})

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
                    member.status = RoomMemberStatus.OFFLINE
                    member.last_seen_at = utcnow()
                    db.add(member)
                    await db.flush()
        except Exception:
            logger.debug("failed to mark room participant offline room=%s student=%s", self.room_id, self.student_id, exc_info=True)

    async def run(self) -> None:
        await self.websocket.accept()
        try:
            if not await self._authenticate_and_authorize():
                return
            await self.hub.register_room_participant(self.room_id, self)
            await self._send_initial_state()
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
                    # Participants are listeners/viewers in Phase Two.
                # Ignore binary audio from participants (no mic mixing).
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.exception("room participant session crashed room=%s", self.room_id)
        finally:
            await self.hub.unregister_room_participant(self.room_id, self.connection_id)
            await self._mark_offline()
