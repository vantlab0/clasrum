"""Room creation and management service (Phase One).

Phase One scope: create, list, retrieve, cancel. No realtime classroom,
no AI lesson creation, no billing, no Grok/Qwen initialization.
"""
from __future__ import annotations

import secrets
import string
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import dtos
from app.contracts.mappers import ensure_utc
from app.core import errors
from app.db.base import utcnow
from app.db.constants import RoomStatus
from app.db.models import Room, User

_ROOM_CODE_ALPHABET = string.ascii_uppercase + string.digits
_ROOM_CODE_LENGTH = 10
_MAX_CODE_ATTEMPTS = 12

_SCHEDULED_STATUSES = {RoomStatus.SCHEDULED, RoomStatus.WAITING}
_RECENT_STATUSES = {RoomStatus.COMPLETED, RoomStatus.CANCELLED, RoomStatus.LIVE}


def _room_code() -> str:
    # Unambiguous-enough alphabet (full A-Z0-9) with secure randomness.
    return "".join(secrets.choice(_ROOM_CODE_ALPHABET) for _ in range(_ROOM_CODE_LENGTH))


async def _allocate_room_code(db: AsyncSession) -> str:
    for _ in range(_MAX_CODE_ATTEMPTS):
        code = _room_code()
        existing = await db.execute(select(Room.id).where(Room.room_code == code))
        if existing.scalar_one_or_none() is None:
            return code
    raise errors.internal_error("Could not allocate a unique room code")


def room_to_summary(room: Room) -> dtos.RoomSummary:
    return dtos.RoomSummary(
        id=room.id,
        topic=room.topic,
        subject_category=room.subject_category,
        learning_level=room.learning_level,
        teaching_methodology=room.teaching_methodology,
        lesson_objective=room.lesson_objective,
        objective_mode=room.objective_mode,
        teaching_mode=room.teaching_mode,
        learning_description=room.learning_description,
        member_capacity=room.member_capacity,
        duration_minutes=room.duration_minutes,
        scheduled_start_at=ensure_utc(room.scheduled_start_at),
        access_mode=room.access_mode,
        room_code=room.room_code,
        status=room.status,
        created_at=ensure_utc(room.created_at) or utcnow(),
        updated_at=ensure_utc(room.updated_at) or utcnow(),
    )


def room_to_detail(room: Room) -> dtos.RoomDetail:
    return dtos.RoomDetail(**room_to_summary(room).model_dump())


async def create_room(
    db: AsyncSession, student: User, request: dtos.CreateRoomRequest
) -> Room:
    scheduled_start_at = request.scheduled_start_at
    if scheduled_start_at is not None:
        if scheduled_start_at.tzinfo is None:
            scheduled_start_at = scheduled_start_at.replace(tzinfo=timezone.utc)
        scheduled_start_at = scheduled_start_at.astimezone(timezone.utc)
        if scheduled_start_at <= datetime.now(timezone.utc):
            raise errors.invalid_arguments(
                "Scheduled time must be in the future",
                details={"field": "scheduled_start_at"},
            )
        status = RoomStatus.SCHEDULED
    else:
        status = RoomStatus.WAITING

    room = Room(
        host_student_id=student.id,
        topic=request.topic,
        subject_category=request.subject_category,
        learning_level=request.learning_level,
        teaching_methodology=request.teaching_methodology,
        lesson_objective=request.lesson_objective,
        objective_mode=request.objective_mode,
        teaching_mode=request.teaching_mode,
        learning_description=request.learning_description,
        member_capacity=request.member_capacity,
        duration_minutes=request.duration_minutes,
        scheduled_start_at=scheduled_start_at,
        access_mode=request.access_mode,
        room_code=await _allocate_room_code(db),
        status=status,
    )
    db.add(room)
    await db.flush()
    return room


async def list_rooms(db: AsyncSession, student: User) -> dtos.RoomListResponse:
    result = await db.execute(
        select(Room)
        .where(Room.host_student_id == student.id)
        .order_by(Room.created_at.desc())
    )
    rooms = list(result.scalars().all())

    scheduled: list[dtos.RoomSummary] = []
    recent: list[dtos.RoomSummary] = []
    for room in rooms:
        summary = room_to_summary(room)
        if room.status in _SCHEDULED_STATUSES:
            scheduled.append(summary)
        else:
            recent.append(summary)

    # Scheduled: soonest first for upcoming; waiting rooms naturally float top.
    scheduled.sort(
        key=lambda r: (
            r.scheduled_start_at is None,
            r.scheduled_start_at or r.created_at,
        )
    )
    return dtos.RoomListResponse(scheduled=scheduled, recent=recent)


async def get_room(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await db.get(Room, room_id)
    if room is None:
        raise errors.not_found("Room not found")
    if room.host_student_id != student.id:
        raise errors.forbidden("Room belongs to another student")
    return room


async def cancel_room(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await get_room(db, student, room_id)
    if room.status == RoomStatus.CANCELLED:
        return room
    if room.status in {RoomStatus.COMPLETED, RoomStatus.LIVE}:
        raise errors.invalid_arguments(
            "Only scheduled or waiting rooms can be cancelled",
            details={"status": room.status},
        )
    room.status = RoomStatus.CANCELLED
    room.updated_at = utcnow()
    db.add(room)
    await db.flush()
    return room
