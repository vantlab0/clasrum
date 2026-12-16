"""Persistence and recovery for the segment teaching engine.

All rows are lesson-scoped and the lesson's ``student_id`` stays the ownership
root.  The functions here are deliberately small and explicit: the
orchestrator persists state at meaningful boundaries (segment generated,
operation committed, utterance started/finished, interruption pushed/popped)
and can rebuild its cursor from ``lesson_teaching_sessions`` after a restart.
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Lesson,
    LessonInterruptionFrameRow,
    LessonRoadmapRow,
    LessonSegmentOperationRow,
    LessonSegmentRow,
    LessonSpeechUtteranceRow,
    LessonTeachingSessionRow,
    ProviderUsageRecord,
)
from app.teaching.contracts import (
    InterruptionFrame,
    LessonRoadmap,
    LessonSegment,
)

logger = logging.getLogger(__name__)


class TeachingPersistenceError(Exception):
    pass


async def _owned_lesson(db: AsyncSession, lesson_id: str, student_id: str | None = None) -> Lesson:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise TeachingPersistenceError(f"lesson {lesson_id!r} does not exist")
    if student_id is not None and lesson.student_id != student_id:
        raise TeachingPersistenceError("lesson belongs to another student")
    return lesson


# -- roadmap ---------------------------------------------------------------


async def save_roadmap(
    db: AsyncSession,
    lesson_id: str,
    roadmap: LessonRoadmap,
    *,
    status: str = "ready",
) -> LessonRoadmapRow:
    await _owned_lesson(db, lesson_id)
    latest = (
        await db.execute(
            select(LessonRoadmapRow)
            .where(LessonRoadmapRow.lesson_id == lesson_id)
            .order_by(LessonRoadmapRow.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    for row in (
        await db.execute(
            select(LessonRoadmapRow).where(
                LessonRoadmapRow.lesson_id == lesson_id,
                LessonRoadmapRow.status == "ready",
            )
        )
    ).scalars():
        row.status = "superseded"
    row = LessonRoadmapRow(
        lesson_id=lesson_id,
        version=(int(latest.version) + 1) if latest else 1,
        topic=roadmap.topic,
        status=status,
        roadmap=roadmap.model_dump(mode="json"),
    )
    db.add(row)
    await db.flush()
    return row


async def latest_roadmap(db: AsyncSession, lesson_id: str) -> LessonRoadmap | None:
    row = (
        await db.execute(
            select(LessonRoadmapRow)
            .where(LessonRoadmapRow.lesson_id == lesson_id, LessonRoadmapRow.status == "ready")
            .order_by(LessonRoadmapRow.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return LessonRoadmap.model_validate(row.roadmap)


# -- segments --------------------------------------------------------------


async def save_segment(
    db: AsyncSession,
    lesson_id: str,
    segment: LessonSegment,
    *,
    roadmap_id: str | None = None,
    status: str = "generated",
    version: int = 1,
    generation_status: str = "ready",
    error: str | None = None,
) -> LessonSegmentRow:
    await _owned_lesson(db, lesson_id)
    row = LessonSegmentRow(
        lesson_id=lesson_id,
        roadmap_id=roadmap_id,
        sequence=segment.sequence,
        version=version,
        status=status,
        speculative=segment.speculative,
        context_hash=segment.context_hash,
        segment=segment.model_dump(mode="json"),
        generation_status=generation_status,
        error=error,
    )
    db.add(row)
    await db.flush()
    return row


async def update_segment_status(
    db: AsyncSession, segment_row_id: str, status: str, *, error: str | None = None
) -> None:
    row = await db.get(LessonSegmentRow, segment_row_id)
    if row is None:
        return
    row.status = status
    row.error = error


async def record_operation(
    db: AsyncSession,
    *,
    lesson_id: str,
    segment_row_id: str,
    operation_id: str,
    tool: str,
    status: str,
    board_event_id: str | None = None,
    board_sequence: int | None = None,
    error: str | None = None,
) -> LessonSegmentOperationRow:
    await _owned_lesson(db, lesson_id)
    row = (
        await db.execute(
            select(LessonSegmentOperationRow).where(
                LessonSegmentOperationRow.operation_id == operation_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = LessonSegmentOperationRow(
            lesson_id=lesson_id,
            segment_id=segment_row_id,
            operation_id=operation_id,
            tool=tool,
        )
        db.add(row)
    row.status = status
    row.board_event_id = board_event_id
    row.board_sequence = board_sequence
    row.error = error
    await db.flush()
    return row


# -- speech ----------------------------------------------------------------


async def record_speech_utterance(
    db: AsyncSession,
    *,
    lesson_id: str,
    segment_id: str,
    utterance_id: str,
    text: str,
    provider: str,
    voice: str | None = None,
    status: str = "pending",
    chunk_count: int = 0,
    audio_seconds: float = 0.0,
    error: str | None = None,
) -> LessonSpeechUtteranceRow:
    await _owned_lesson(db, lesson_id)
    row = (
        await db.execute(
            select(LessonSpeechUtteranceRow).where(
                LessonSpeechUtteranceRow.utterance_id == utterance_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = LessonSpeechUtteranceRow(
            lesson_id=lesson_id,
            segment_id=segment_id,
            utterance_id=utterance_id,
            provider=provider,
            text=text[:4000],
        )
        db.add(row)
    row.status = status
    row.voice = voice
    row.chunk_count = int(chunk_count)
    row.audio_seconds = float(audio_seconds)
    row.error = error
    await db.flush()
    return row


# -- interruption stack ----------------------------------------------------


async def save_interruption_frame(
    db: AsyncSession,
    lesson_id: str,
    frame: InterruptionFrame,
    *,
    status: str = "open",
) -> LessonInterruptionFrameRow:
    await _owned_lesson(db, lesson_id)
    row = LessonInterruptionFrameRow(
        lesson_id=lesson_id,
        frame_id=frame.id,
        depth=frame.depth,
        question=frame.question,
        answer_segment_id=frame.answer_segment_id,
        cursor=frame.cursor.model_dump(mode="json"),
        status=status,
    )
    db.add(row)
    await db.flush()
    return row


async def resolve_interruption_frame(
    db: AsyncSession, frame_id: str, *, status: str = "resumed"
) -> None:
    row = (
        await db.execute(
            select(LessonInterruptionFrameRow)
            .where(
                LessonInterruptionFrameRow.frame_id == frame_id,
                LessonInterruptionFrameRow.status == "open",
            )
            .order_by(LessonInterruptionFrameRow.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        row.status = status


async def open_interruption_frames(
    db: AsyncSession, lesson_id: str
) -> list[LessonInterruptionFrameRow]:
    return list(
        (
            await db.execute(
                select(LessonInterruptionFrameRow)
                .where(
                    LessonInterruptionFrameRow.lesson_id == lesson_id,
                    LessonInterruptionFrameRow.status == "open",
                )
                .order_by(LessonInterruptionFrameRow.depth)
            )
        ).scalars()
    )


# -- session cursor --------------------------------------------------------


async def save_teaching_session(
    db: AsyncSession,
    lesson_id: str,
    snapshot: dict[str, Any],
    *,
    status: str = "active",
) -> LessonTeachingSessionRow:
    await _owned_lesson(db, lesson_id)
    row = (
        await db.execute(
            select(LessonTeachingSessionRow).where(
                LessonTeachingSessionRow.lesson_id == lesson_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = LessonTeachingSessionRow(lesson_id=lesson_id)
        db.add(row)
    row.phase = str(snapshot.get("phase") or "PLANNING")[:24]
    row.cursor = dict(snapshot.get("cursor") or {})
    row.snapshot = dict(snapshot)
    row.last_event_sequence = int(snapshot.get("last_event_sequence") or 0)
    row.status = status
    await db.flush()
    return row


async def load_teaching_session(
    db: AsyncSession, lesson_id: str
) -> dict[str, Any] | None:
    row = (
        await db.execute(
            select(LessonTeachingSessionRow).where(
                LessonTeachingSessionRow.lesson_id == lesson_id
            )
        )
    ).scalar_one_or_none()
    return dict(row.snapshot) if row is not None and row.snapshot else None


# -- usage -----------------------------------------------------------------


async def record_provider_usage(
    db: AsyncSession,
    *,
    provider: str,
    purpose: str,
    usage: dict[str, Any],
    student_id: str | None = None,
    lesson_id: str | None = None,
    model: str | None = None,
    detail: dict[str, Any] | None = None,
) -> ProviderUsageRecord:
    row = ProviderUsageRecord(
        student_id=student_id or None,
        lesson_id=lesson_id or None,
        provider=provider,
        model=model,
        purpose=purpose,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        audio_seconds=float(usage.get("audio_seconds") or 0.0),
        requests=int(usage.get("requests") or 1),
        failures=int(usage.get("failures") or 0),
        detail=dict(detail or {}),
    )
    db.add(row)
    await db.flush()
    return row


async def usage_totals(
    db: AsyncSession, lesson_id: str
) -> dict[str, dict[str, float]]:
    """Aggregate usage per provider for one lesson (wallet enforcement input)."""
    rows = (
        await db.execute(
            select(ProviderUsageRecord).where(ProviderUsageRecord.lesson_id == lesson_id)
        )
    ).scalars()
    totals: dict[str, dict[str, float]] = {}
    for row in rows:
        bucket = totals.setdefault(
            row.provider,
            {"input_tokens": 0, "output_tokens": 0, "audio_seconds": 0, "requests": 0, "failures": 0},
        )
        bucket["input_tokens"] += int(row.input_tokens)
        bucket["output_tokens"] += int(row.output_tokens)
        bucket["audio_seconds"] += float(row.audio_seconds)
        bucket["requests"] += int(row.requests)
        bucket["failures"] += int(row.failures)
    return totals


__all__ = [
    "TeachingPersistenceError",
    "latest_roadmap",
    "load_teaching_session",
    "open_interruption_frames",
    "record_operation",
    "record_provider_usage",
    "record_speech_utterance",
    "resolve_interruption_frame",
    "save_interruption_frame",
    "save_roadmap",
    "save_segment",
    "save_teaching_session",
    "update_segment_status",
    "usage_totals",
]
