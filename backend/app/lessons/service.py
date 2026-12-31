"""Lesson lifecycle service: create, list, detail, resume, end.

Teaching truth lives in the LangGraph checkpoint (thread id == lesson id);
``lessons`` rows are the durable index the REST layer reads. The service is the
only place that mutates lesson lifecycle columns, and it delegates all teaching
state transitions to ``app.graph.service``.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import dtos
from app.contracts.mappers import ensure_utc, lesson_detail, lesson_summary
from app.core import errors
from app.db.base import utcnow
from app.db.constants import LessonStatus
from app.db.models import Lesson, User
from app.db.repositories import (
    board_events_after,
    create_lesson as create_lesson_row,
    get_lesson_plan,
    latest_board_snapshot,
    lesson_has_notes,
    lesson_has_transcript,
    list_assessments,
    list_lessons as list_lesson_rows,
    notes_presence_map,
    transcript_presence_map,
    update_lesson as update_lesson_row,
)
from app.graph import service as graph_service
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor
from app.lessons.transcripts import fetch_entries

logger = logging.getLogger(__name__)

ENDED_STATUSES = frozenset({LessonStatus.COMPLETED, LessonStatus.ABANDONED})
RESUMABLE_STATUSES = frozenset(
    {LessonStatus.CREATED, LessonStatus.LIVE, LessonStatus.PAUSED}
)


async def _graph_teaching_state(lesson_id: str) -> dict | None:
    """Read teaching state; graph outages must not break REST reads."""
    try:
        state = await graph_service.get_teaching_state(lesson_id)
    except Exception:  # pragma: no cover - defensive against graph/storage faults
        logger.warning("teaching state unavailable for lesson %s", lesson_id, exc_info=True)
        return None
    return state if isinstance(state, dict) else None


async def build_lesson_detail(
    db: AsyncSession,
    lesson: Lesson,
    *,
    now: datetime | None = None,
    teaching_state: dict | None = None,
    assessment_summary: str | None = None,
) -> dtos.LessonDetail:
    """Assemble the complete ``LessonDetail`` DTO for one lesson."""
    plan = await get_lesson_plan(db, lesson.id)
    state = teaching_state if teaching_state is not None else await _graph_teaching_state(lesson.id)
    has_transcript = await lesson_has_transcript(db, lesson.id)
    has_notes = await lesson_has_notes(db, lesson.id)
    if assessment_summary is None:
        assessment_summary = await _assessment_summary(db, lesson, state)
    return lesson_detail(
        lesson,
        plan=plan,
        teaching_state=state,
        has_transcript=has_transcript,
        has_notes=has_notes,
        assessment_summary=assessment_summary,
        now=now,
    )


async def _assessment_summary(
    db: AsyncSession, lesson: Lesson, state: dict | None
) -> str | None:
    meta = lesson.session_metadata or {}
    stored = meta.get("assessment_summary")
    if stored:
        return str(stored)
    if state and state.get("assessment_summary"):
        return str(state["assessment_summary"])
    rows = await list_assessments(db, lesson.id)
    if not rows:
        return None
    answered = [row for row in rows if row.correct is not None]
    if not answered:
        return f"{len(rows)} check question{'s' if len(rows) != 1 else ''} asked"
    correct = sum(1 for row in answered if row.correct)
    return (
        f"{correct}/{len(answered)} check questions correct"
        f" ({len(rows)} asked)"
    )


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


async def create_lesson(
    db: AsyncSession, student: User, request: dtos.CreateLessonRequest
) -> Lesson:
    """Create the DB lesson and initialise its LangGraph state + plan."""
    # Lesson creation itself is free. Subscription gating (entitlement +
    # today's remaining minutes) starts in the realtime hub when the live
    # socket opens (see app.payments.live_billing); a student without an
    # entitled subscription is stopped there with the subscription sheet.
    # Attached images are converted to a text equivalent (vision model,
    # LaTeX for math/physics) that REPLACES the description area; the
    # realtime tutor then receives text only — raw image delivery is the
    # fallback when describing is unavailable or already done by the UI.
    described_text: str | None = None
    if request.images and not request.images_described:
        try:
            from app.config import get_settings
            from app.learning_context import describe_images

            described_text = await describe_images(
                list(request.images), get_settings()
            )
        except Exception:  # pragma: no cover - describe must never block creation
            logger.warning("server-side image describe failed during lesson creation", exc_info=True)
            described_text = None
    images_as_text = bool(request.images) and (
        described_text is not None or request.images_described
    )
    if described_text:
        user_text = (request.description or "").strip()
        lesson_description = described_text
        if user_text and user_text not in described_text:
            lesson_description = f"{described_text}\n\nStudent's note: {user_text}"
    else:
        lesson_description = request.description
    # Duration is model-estimated unless the caller pinned one explicitly.
    effective_duration = request.duration_minutes
    if effective_duration is None:
        try:
            from app.config import get_settings
            from app.learning_context import estimate_lesson_duration

            effective_duration = await estimate_lesson_duration(
                request.topic,
                request.learning_level,
                lesson_description,
                get_settings(),
            )
        except Exception:  # pragma: no cover - estimation must never block creation
            logger.warning("duration estimation failed during lesson creation", exc_info=True)
            effective_duration = 30
        logger.info(
            "lesson duration estimated topic=%s minutes=%s",
            request.topic, effective_duration,
        )
    session_metadata: dict[str, Any] = {
        "teaching_mode": request.teaching_mode or "detailed",
    }
    # AI-generated lesson config (optional) - store as extra context, never as
    # execution instructions. Registry resolution remains authoritative.
    lesson_config = getattr(request, "lesson_config", None)
    if isinstance(lesson_config, dict) and lesson_config:
        from app.lesson_config.service import _normalize as _normalize_lesson_config
        try:
            normalized_cfg = _normalize_lesson_config(lesson_config, topic=request.topic)
        except Exception:
            normalized_cfg = {k: v for k, v in lesson_config.items() if isinstance(k, str)}
        session_metadata["lesson_config"] = normalized_cfg
        # Fill missing registry selections from the normalized AI config.
        request_subject = request.subject_category or normalized_cfg.get("subject_category")
        request_method = request.teaching_methodology or normalized_cfg.get("teaching_methodology")
        request_objective = request.lesson_objective or normalized_cfg.get("lesson_objective")
        request_mode = request.objective_mode or normalized_cfg.get("objective_mode")
    else:
        request_subject = request.subject_category
        request_method = request.teaching_methodology
        request_objective = request.lesson_objective
        request_mode = request.objective_mode

    # Resolve the Teaching Methodology Engine once, at creation, and persist
    # the immutable snapshot. Resuming a lesson restores this exact snapshot.
    from app.teaching_profiles import registry as teaching_profiles

    session_metadata.update(
        teaching_profiles.lesson_profile_metadata(
            request_subject,
            request_method,
            request_objective,
            request_mode,
        )
    )
    if request.student_question and request.student_question.strip():
        session_metadata["teaching_profile"]["student_question"] = (
            request.student_question.strip()[:4000]
        )
    # Keep the AI teaching approach/focus as human-readable context for the tutor.
    if isinstance(lesson_config, dict) and lesson_config:
        cfg = session_metadata.get("lesson_config") or {}
        extras = []
        for label, key in (("Domain", "domain"), ("Category", "category"), ("Subcategory", "subcategory"), ("Learning focus", "learning_focus"), ("Teaching approach", "teaching_approach"), ("Academic level", "academic_level")):
            val = (cfg.get(key) or "").strip() if isinstance(cfg.get(key), str) else ""
            if val:
                extras.append(f"{label}: {val}")
        if extras:
            session_metadata["lesson_config_summary"] = " | ".join(extras)[:1200]
    if images_as_text:
        session_metadata["image_described"] = True
    elif request.images:
        session_metadata["attached_images"] = list(request.images)
    lesson = await create_lesson_row(
        db,
        student_id=student.id,
        topic=request.topic,
        subject=request.subject,
        learning_level=request.learning_level,
        duration_minutes=effective_duration,
        status=LessonStatus.CREATED,
        # Live-tutorial lessons are structured topic lessons, never MiniGPT
        # general chats (the old general_chat default hid them from the
        # Home Recent Sessions list).
        mode="topic_learning",
        session_metadata=session_metadata,
    )
    # Persist the optional teaching context supplied by the Home setup sheet
    # (or the vision-generated image description replacing it).
    lesson.learning_description = lesson_description
    now = utcnow()
    lesson.started_at = now
    lesson.last_activity_at = now
    await db.flush()

    try:
        result = await graph_service.start_lesson(db, lesson)
    except Exception as exc:
        logger.exception("graph start_lesson failed for lesson %s", lesson.id)
        raise errors.internal_error("Could not initialise the lesson state") from exc
    if not isinstance(result, dict):
        raise errors.internal_error("Lesson state initialisation returned no state")

    state = result.get("state") or {}
    plan = result.get("plan") or {}
    _apply_state_to_lesson(lesson, state)
    if plan:
        meta = dict(lesson.session_metadata or {})
        concepts = plan.get("concepts") or []
        if concepts and not lesson.current_concept:
            first = concepts[0]
            if isinstance(first, dict) and first.get("id"):
                lesson.current_concept = str(first["id"])
                meta["current_concept_title"] = first.get("title")
        lesson.session_metadata = meta
    # The graph service owns the lesson_plans row; only make sure one exists.
    plan_row = await get_lesson_plan(db, lesson.id)
    if plan_row is None and plan:
        logger.warning(
            "graph service did not persist lesson_plans for lesson %s; "
            "detail responses will use an empty plan until it does",
            lesson.id,
        )
    await db.flush()
    return lesson


def _apply_state_to_lesson(lesson: Lesson, state: dict) -> None:
    """Copy denormalised resume fields from graph state onto the lesson row."""
    if not isinstance(state, dict):
        return
    status = state.get("status")
    if isinstance(status, str) and status in LessonStatus.ALL:
        lesson.status = status
    if state.get("current_concept"):
        lesson.current_concept = str(state["current_concept"])
    progress = state.get("progress")
    if progress is not None:
        try:
            lesson.progress = max(0.0, min(1.0, float(progress)))
        except (TypeError, ValueError):
            pass
    for field in ("board_revision", "last_board_sequence", "elapsed_seconds"):
        value = state.get(field)
        if value is not None:
            try:
                setattr(lesson, field, max(0, int(value)))
            except (TypeError, ValueError):
                pass
    lesson.updated_at = utcnow()


# ---------------------------------------------------------------------------
# list / detail
# ---------------------------------------------------------------------------


async def list_lessons(
    db: AsyncSession,
    student: User,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dtos.LessonListResponse:
    if status is not None and status not in LessonStatus.ALL:
        raise errors.invalid_arguments(
            f"status must be one of {sorted(LessonStatus.ALL)}",
            details={"field": "status", "allowed": sorted(LessonStatus.ALL)},
        )
    lessons, total = await list_lesson_rows(
        db, student.id, status=status, limit=limit, offset=offset
    )
    lesson_ids = [lesson.id for lesson in lessons]
    transcript_map = await transcript_presence_map(db, lesson_ids)
    notes_map = await notes_presence_map(db, lesson_ids)
    items = [
        lesson_summary(
            lesson,
            has_transcript=transcript_map.get(lesson.id, 0) > 0,
            has_notes=notes_map.get(lesson.id, 0) > 0,
        )
        for lesson in lessons
    ]
    totals = await _usage_totals(db, student.id, status=status)
    return dtos.LessonListResponse(
        items=items,
        total=int(total),
        limit=int(limit),
        offset=int(offset),
        total_time_spent_seconds=totals[0],
        total_input_tokens=totals[1],
        total_output_tokens=totals[2],
        total_tokens=totals[3],
        total_billed_tokens=totals[1] + totals[2],
    )


async def _usage_totals(
    db: AsyncSession, student_id: str, *, status: str | None = None
) -> tuple[int, int, int, int]:
    """(time_spent, billed_input, billed_output, display_total) over all lessons.

    Summed with the same per-lesson definitions the cards display
    (``time_spent_seconds`` / ``display_total_tokens`` mappers), so the
    totals always equal the sum of the cards. Per-student lesson counts
    are small; loading the rows is fine.
    """
    from sqlalchemy import select

    from app.contracts.mappers import display_total_tokens, time_spent_seconds

    stmt = select(Lesson).where(Lesson.student_id == student_id)
    if status is not None:
        stmt = stmt.where(Lesson.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return (
        sum(time_spent_seconds(row) for row in rows),
        sum(max(int(getattr(r, "input_tokens", 0) or 0), 0) for r in rows),
        sum(max(int(getattr(r, "output_tokens", 0) or 0), 0) for r in rows),
        sum(display_total_tokens(row) for row in rows),
    )


# ---------------------------------------------------------------------------
# lifecycle transitions
# ---------------------------------------------------------------------------


async def touch_lesson(db: AsyncSession, lesson: Lesson) -> Lesson:
    lesson.last_activity_at = utcnow()
    await db.flush()
    return lesson


async def update_lesson_state(
    db: AsyncSession,
    lesson: Lesson,
    *,
    status: str | None = None,
    current_concept: str | None = None,
    progress: float | None = None,
    board_revision: int | None = None,
    last_board_sequence: int | None = None,
    elapsed_seconds: int | None = None,
    extra_metadata: dict | None = None,
) -> Lesson:
    fields: dict = {}
    if status is not None:
        if status not in LessonStatus.ALL:
            raise errors.invalid_arguments(f"unknown lesson status: {status}")
        fields["status"] = status
    if current_concept is not None:
        fields["current_concept"] = current_concept
    if progress is not None:
        fields["progress"] = max(0.0, min(1.0, float(progress)))
    if board_revision is not None:
        fields["board_revision"] = max(0, int(board_revision))
    if last_board_sequence is not None:
        fields["last_board_sequence"] = max(0, int(last_board_sequence))
    if elapsed_seconds is not None:
        fields["elapsed_seconds"] = max(0, int(elapsed_seconds))
    if extra_metadata:
        meta = dict(lesson.session_metadata or {})
        meta.update(extra_metadata)
        fields["session_metadata"] = meta
    fields["last_activity_at"] = utcnow()
    return await update_lesson_row(db, lesson, **fields)


async def resume_lesson(
    db: AsyncSession, lesson: Lesson
) -> tuple[Lesson, dtos.BoardSnapshotEnvelope, int, bool]:
    """Re-open a lesson for a live session.

    Returns ``(lesson, board_snapshot, transcript_cursor, needs_notes_prompt)``.

    Ended lessons can be continued: reopen in place so board/transcript/
    checkpoint context is preserved and the tutor can pick up where it left off.
    """
    reopened_from = None
    if lesson.status in ENDED_STATUSES:
        reopened_from = lesson.status
        lesson.status = LessonStatus.PAUSED
        lesson.ended_at = None
        meta = dict(lesson.session_metadata or {})
        meta.update({
            "reopened_at": utcnow().isoformat(),
            "reopened_from_status": reopened_from,
        })
        lesson.session_metadata = meta
    prompt = await needs_notes_prompt(db, lesson)
    state = await graph_service.load_lesson_state(lesson.id)
    if state is None:
        # Checkpoint missing (fresh dev DB / wiped LangGraph store): re-create
        # the deterministic initial state. start_lesson is idempotent.
        logger.info("re-initialising graph state for lesson %s", lesson.id)
        try:
            await graph_service.start_lesson(db, lesson)
        except Exception as exc:
            logger.exception("graph start_lesson (resume) failed for lesson %s", lesson.id)
            raise errors.internal_error("Could not restore the lesson state") from exc
    else:
        _apply_state_to_lesson(lesson, state)

    now = utcnow()
    lesson.last_activity_at = now
    if reopened_from and lesson.status in ENDED_STATUSES:
        # Graph state may still say completed; reopened lessons should be live.
        lesson.status = LessonStatus.PAUSED
        lesson.ended_at = None
    if lesson.status in RESUMABLE_STATUSES:
        lesson.status = LessonStatus.LIVE
        if lesson.started_at is None:
            lesson.started_at = now
    if lesson.started_at is None:
        lesson.started_at = now
    # Sync board_revision from the append-only event log so the lesson row
    # reflects the actual board state (graph state may carry a stale value).
    from sqlalchemy import func, select
    from app.db.models import LessonBoardEvent

    max_rev = (
        await db.execute(
            select(func.max(LessonBoardEvent.board_revision)).where(
                LessonBoardEvent.lesson_id == lesson.id
            )
        )
    ).scalar_one_or_none()
    if max_rev:
        lesson.board_revision = max(int(lesson.board_revision or 0), int(max_rev))
    await db.flush()

    board = await get_board_snapshot(db, lesson)
    cursor = await get_transcript_cursor(db, lesson.id)
    return lesson, board, cursor, prompt


async def end_lesson(
    db: AsyncSession, lesson: Lesson, reason: str | None = None
) -> Lesson:
    """Finish the lesson: generate the final summary, persist lifecycle columns."""
    if lesson.status in ENDED_STATUSES and lesson.ended_at is not None:
        return lesson
    try:
        result = await graph_service.finish_lesson(
            db, lesson.id, reason=reason or "student_ended"
        )
    except Exception as exc:
        logger.exception("graph finish_lesson failed for lesson %s", lesson.id)
        raise errors.internal_error("Could not finish the lesson") from exc
    state = result if isinstance(result, dict) else {}
    now = utcnow()
    _apply_state_to_lesson(lesson, state)

    lesson.status = LessonStatus.COMPLETED
    lesson.ended_at = now
    lesson.last_activity_at = now
    lesson.notes_prompted = False
    meta = dict(lesson.session_metadata or {})
    if reason:
        meta["end_reason"] = reason
    summary = state.get("summary") or state.get("assessment_summary")
    if isinstance(summary, str) and summary.strip():
        meta["assessment_summary"] = summary.strip()
    lesson.session_metadata = meta
    started = ensure_utc(lesson.started_at)
    if started is not None:
        # When finishing, elapsed = full duration so remaining_seconds is 0.
        # (Actual time spent for display lives in live_seconds /
        # time_spent_seconds; elapsed_seconds keeps its teaching meaning.)
        lesson.elapsed_seconds = int(lesson.duration_minutes or 0) * 60
    else:
        lesson.elapsed_seconds = 0

    # Keep linked room in sync when the host lesson ends.
    try:
        from sqlalchemy import select
        from app.db.models import Room as _Room
        room = (await db.execute(select(_Room).where(_Room.lesson_id == lesson.id))).scalar_one_or_none()
        if room is not None and room.status not in {"ended", "completed", "cancelled"}:
            room.status = "ended"
            room.ended_at = now
            room.updated_at = now
    except Exception:
        logger.exception("failed to sync room status for ended lesson %s", lesson.id)

    await db.flush()
    return lesson


async def needs_notes_prompt(db: AsyncSession, lesson: Lesson) -> bool:
    """Notes saving is no longer offered from live tutorials."""
    return False


async def mark_notes_prompted(db: AsyncSession, lesson: Lesson) -> None:
    if not lesson.notes_prompted:
        lesson.notes_prompted = True
        lesson.updated_at = utcnow()
        await db.flush()


# ---------------------------------------------------------------------------
# transcript helpers for routers
# ---------------------------------------------------------------------------


async def list_transcript(
    db: AsyncSession, lesson_id: str
) -> list[dtos.TranscriptEntry]:
    from app.contracts.mappers import transcript_entry_to_dto

    rows = await fetch_entries(db, lesson_id)
    return [transcript_entry_to_dto(row) for row in rows]


async def board_events(
    db: AsyncSession, lesson_id: str, *, after_sequence: int = 0
) -> list[dtos.BoardEvent]:
    from app.contracts.mappers import board_event_to_dto

    rows = await board_events_after(db, lesson_id, after_sequence=after_sequence)
    return [board_event_to_dto(row) for row in rows]


__all__ = [
    "board_events",
    "build_lesson_detail",
    "create_lesson",
    "end_lesson",
    "get_board_snapshot",
    "list_lessons",
    "list_transcript",
    "mark_notes_prompted",
    "needs_notes_prompt",
    "resume_lesson",
    "touch_lesson",
    "update_lesson_state",
]
