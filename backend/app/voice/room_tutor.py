"""Room-owned tutor session scaffolding.

Target end-state (Phase 3): the room owns one realtime tutor session
(Qwen/Grok) and broadcasts audio/transcript/board/teacher-state to all room
connections. The host is just a role on the room WS, not the owner of the AI
socket.

Current transitional state: the tutor engine still runs inside
`LessonVoiceSession` (lesson WS) because it owns provider I/O, billing, and tool
execution. This module provides the room-level control surface so callers can
resolve/start/stop the room tutor without knowing lesson-socket details.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.db.models import Lesson, Room
from app.db.session import session_scope

logger = logging.getLogger(__name__)


@dataclass
class RoomTutorState:
    room_id: str
    lesson_id: str | None
    active: bool
    provider: str | None = None


class RoomTutorController:
    """Room-level tutor control surface.

    Transitional: resolves the underlying lesson voice session from the hub.
    Future: owns a headless realtime tutor session per room.
    """

    def __init__(self, hub: Any) -> None:
        self.hub = hub

    async def get_state(self, room_id: str) -> RoomTutorState:
        async with session_scope() as db:
            room = await db.get(Room, room_id)
            if room is None:
                return RoomTutorState(room_id=room_id, lesson_id=None, active=False)
            lesson_id = room.lesson_id
            provider = None
            active = False
            if lesson_id:
                session = self.hub.sockets.get(str(lesson_id))
                if session is not None:
                    active = True
                    provider = getattr(session, "provider_name", None)
            return RoomTutorState(room_id=room_id, lesson_id=lesson_id, active=active, provider=provider)

    async def ensure_room_lesson(self, room_id: str) -> str | None:
        state = await self.get_state(room_id)
        return state.lesson_id

    async def stop(self, room_id: str, *, reason: str = "host_stopped") -> bool:
        """Stop the active tutor session for a room (transitional: closes lesson session)."""
        state = await self.get_state(room_id)
        if not state.lesson_id:
            return False
        session = self.hub.sockets.get(str(state.lesson_id))
        if session is None:
            return False
        try:
            await session._finalize("ended", close_code=4004)
        except Exception:
            logger.exception("failed to stop room tutor room=%s lesson=%s", room_id, state.lesson_id)
            return False
        return True
