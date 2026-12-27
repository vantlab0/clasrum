"""Classroom room management endpoints (Phase One + Phase Two)."""
from __future__ import annotations

from fastapi import APIRouter

from app.contracts import dtos
from app.core.deps import CurrentStudent, DbSession
from app.rooms import service as rooms_service

router = APIRouter(prefix="/rooms", tags=["rooms"])


@router.post("", response_model=dtos.RoomDetail)
async def create_room(
    payload: dtos.CreateRoomRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.create_room(db, student, payload)
    return await rooms_service.room_to_detail(db, room)


@router.get("", response_model=dtos.RoomListResponse)
async def list_rooms(
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomListResponse:
    return await rooms_service.list_rooms(db, student)


@router.post("/join", response_model=dtos.RoomJoinResponse)
async def join_room(
    payload: dtos.JoinRoomRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomJoinResponse:
    room, member = await rooms_service.join_room(db, student, payload.room_code)
    return dtos.RoomJoinResponse(
        room=await rooms_service.room_to_detail(db, room),
        role=member.role,
        lesson_id=room.lesson_id,
    )


@router.get("/{room_id}", response_model=dtos.RoomDetail)
async def get_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.get_room_for_user(db, student, room_id)
    return await rooms_service.room_to_detail(db, room)


@router.post("/{room_id}/cancel", response_model=dtos.RoomDetail)
async def cancel_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.cancel_room(db, student, room_id)
    return await rooms_service.room_to_detail(db, room)


@router.post("/{room_id}/start", response_model=dtos.RoomStartResponse)
async def start_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomStartResponse:
    room, _lesson, detail = await rooms_service.start_room(db, student, room_id)
    return dtos.RoomStartResponse(
        room=await rooms_service.room_to_detail(db, room),
        lesson_id=detail.id,
        lesson=detail,
    )


@router.post("/{room_id}/leave", response_model=dtos.RoomDetail)
async def leave_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.leave_room(db, student, room_id)
    return await rooms_service.room_to_detail(db, room)


@router.post("/{room_id}/end", response_model=dtos.RoomDetail)
async def end_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room, _lesson = await rooms_service.end_room(db, student, room_id)
    # Notify connected participants (best effort).
    try:
        from app.voice.router import get_hub

        hub = get_hub()
        await hub.broadcast_room_event(
            room.id,
            {"type": "room.ended", "room_id": room.id, "reason": "host_ended"},
        )
        await hub.close_room_participants(room.id, reason="room_ended")
    except Exception:
        pass
    return await rooms_service.room_to_detail(db, room)


@router.get("/{room_id}/members", response_model=dtos.RoomMembersResponse)
async def list_room_members(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomMembersResponse:
    return await rooms_service.list_members(db, student, room_id)
