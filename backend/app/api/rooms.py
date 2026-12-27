"""Classroom room management endpoints (Phase One).

Rooms are scheduled/managed group-learning containers. This phase does NOT
create Lesson rows, initialize LangGraph, connect to Grok/Qwen, or start
any realtime/billing session.
"""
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
    return rooms_service.room_to_detail(room)


@router.get("", response_model=dtos.RoomListResponse)
async def list_rooms(
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomListResponse:
    return await rooms_service.list_rooms(db, student)


@router.get("/{room_id}", response_model=dtos.RoomDetail)
async def get_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.get_room(db, student, room_id)
    return rooms_service.room_to_detail(room)


@router.post("/{room_id}/cancel", response_model=dtos.RoomDetail)
async def cancel_room(
    room_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.RoomDetail:
    room = await rooms_service.cancel_room(db, student, room_id)
    return rooms_service.room_to_detail(room)
