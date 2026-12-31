"""Room-scoped board facade.

Phase 4: room is the classroom. The room owns a shared board document.
Implementation: board/transcript rows carry room_id (and lesson_id for the
backing room document). Room reads prefer room_id so room replay is independent
from 1:1 lesson APIs.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Lesson, LessonBoardEvent, LessonBoardSnapshot, LessonTranscriptEntry, Room
from app.lessons.board_reads import get_board_snapshot


async def get_room_board_snapshot(db: AsyncSession, room: Room, *, include_events: bool = True):
    # Prefer room-native rows (room_id) for replay; fall back to backing lesson doc.
    if room.id:
        snap = (
            await db.execute(
                select(LessonBoardSnapshot)
                .where(LessonBoardSnapshot.room_id == room.id)
                .order_by(LessonBoardSnapshot.revision.desc())
            )
        ).scalars().first()
        if snap is not None or include_events:
            events = []
            if include_events:
                rows = (
                    await db.execute(
                        select(LessonBoardEvent)
                        .where(LessonBoardEvent.room_id == room.id)
                        .order_by(LessonBoardEvent.sequence.asc())
                    )
                ).scalars().all()
                events = [
                    {
                        "event_id": r.event_id,
                        "sequence": r.sequence,
                        "type": r.event_type,
                        "board_revision": r.board_revision,
                        "stroke_id": r.stroke_id,
                        "element_id": r.element_id,
                        "payload": r.payload_json or {},
                        "source": r.source,
                        "caused_by_event_id": r.caused_by_event_id,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                    }
                    for r in rows
                ]
            if snap is not None or events:
                doc = dict(snap.document or {}) if snap is not None else {"elements": [], "strokes": [], "last_sequence": 0, "version": 2}
                return {
                    "lesson_id": room.lesson_id,
                    "room_id": room.id,
                    "board_revision": int(doc.get("last_sequence") or (snap.revision if snap else 0) or 0),
                    "last_sequence": int(doc.get("last_sequence") or (snap.last_sequence if snap else 0) or 0),
                    "active_strokes": list(doc.get("strokes") or []),
                    "elements": list(doc.get("elements") or []),
                    "updated_at": (snap.created_at.isoformat() if snap and snap.created_at else None),
                    "snapshot": {"revision": int(snap.revision), "last_sequence": int(snap.last_sequence), "document": doc} if snap is not None else None,
                    "events": events if include_events else None,
                }
    # Fallback for older rooms before room_id backfill.
    if not room.lesson_id:
        return None
    lesson = await db.get(Lesson, room.lesson_id)
    if lesson is None:
        return None
    board = await get_board_snapshot(db, lesson, include_events=include_events)
    if isinstance(board, dict):
        board = {"room_id": room.id, **board}
    return board


async def get_room_board_or_404(db: AsyncSession, room: Room, *, include_events: bool = True):
    return await get_room_board_snapshot(db, room, include_events=include_events)


async def get_room_replay_state(db: AsyncSession, room: Room) -> dict:
    board = await get_room_board_snapshot(db, room, include_events=True)
    # transcript cursor by room_id
    last_seq = (
        await db.execute(
            select(LessonTranscriptEntry.sequence)
            .where(LessonTranscriptEntry.room_id == room.id)
            .order_by(LessonTranscriptEntry.sequence.desc())
        )
    ).scalars().first()
    if last_seq is None and room.lesson_id:
        last_seq = (
            await db.execute(
                select(LessonTranscriptEntry.sequence)
                .where(LessonTranscriptEntry.lesson_id == room.lesson_id)
                .order_by(LessonTranscriptEntry.sequence.desc())
            )
        ).scalars().first()
    return {
        "room_id": room.id,
        "lesson_id": room.lesson_id,
        "status": room.status,
        "board": board,
        "transcript_cursor": int(last_seq or 0),
    }
