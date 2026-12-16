"""Read/write REST surface for the segment-based teaching engine.

The live engine runs on the lesson WebSocket; these endpoints expose its
persisted state for recovery UIs, debugging and cost dashboards.  Ownership is
enforced exactly like every other lesson-scoped route (``require_lesson_owner``
-> ``lessons.student_id``).
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.deps import CurrentStudent, DbSession, require_lesson_owner
from app.db.models import LessonSegmentRow
from app.teaching.persistence import (
    latest_roadmap,
    load_teaching_session,
    open_interruption_frames,
    usage_totals,
)

router = APIRouter(prefix="/lessons/{lesson_id}/teaching", tags=["teaching"])


@router.get("/state")
async def teaching_state(
    lesson_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    """Roadmap, cursor, phase and open interruption depth for one lesson."""
    lesson = await require_lesson_owner(lesson_id, student, db)
    roadmap = await latest_roadmap(db, lesson_id)
    snapshot = await load_teaching_session(db, lesson_id) or {}
    frames = await open_interruption_frames(db, lesson_id)
    return {
        "lesson_id": lesson.id,
        "engine": "segment",
        "phase": snapshot.get("phase"),
        "cursor": snapshot.get("cursor") or {},
        "roadmap": roadmap.model_dump(mode="json") if roadmap else None,
        "queued_segments": len(snapshot.get("queue") or []),
        "interruption_depth": len(frames),
        "last_event_sequence": int(snapshot.get("last_event_sequence") or 0),
        "completed_operations": snapshot.get("completed_operations") or [],
        "pending_operations": snapshot.get("pending_operations") or [],
        "generation_metrics": snapshot.get("generation_metrics") or {},
    }


@router.get("/segments")
async def teaching_segments(
    lesson_id: str,
    student: CurrentStudent,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    """Recently generated segments (speculative ones included, flagged)."""
    await require_lesson_owner(lesson_id, student, db)
    rows = (
        await db.execute(
            select(LessonSegmentRow)
            .where(LessonSegmentRow.lesson_id == lesson_id)
            .order_by(LessonSegmentRow.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {
        "lesson_id": lesson_id,
        "segments": [
            {
                "id": row.id,
                "sequence": row.sequence,
                "version": row.version,
                "status": row.status,
                "speculative": bool(row.speculative),
                "generation_status": row.generation_status,
                "segment": row.segment,
                "error": row.error,
            }
            for row in rows
        ],
    }


@router.get("/usage")
async def teaching_usage(
    lesson_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    """Per-provider usage for this lesson (cost tracking / wallet input)."""
    await require_lesson_owner(lesson_id, student, db)
    return {"lesson_id": lesson_id, "providers": await usage_totals(db, lesson_id)}


@router.get("/session")
async def teaching_session(
    lesson_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    """The persisted orchestrator snapshot (recovery/debug view)."""
    await require_lesson_owner(lesson_id, student, db)
    snapshot = await load_teaching_session(db, lesson_id)
    if snapshot is None:
        return {"lesson_id": lesson_id, "session": None}
    return {
        "lesson_id": lesson_id,
        "session": {
            "version": snapshot.get("version"),
            "phase": snapshot.get("phase"),
            "cursor": snapshot.get("cursor"),
            "queue_length": len(snapshot.get("queue") or []),
            "interruption_depth": len(snapshot.get("interruption_stack") or []),
            "last_event_sequence": snapshot.get("last_event_sequence"),
        },
    }
