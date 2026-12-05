"""MinGPT conversation voice sessions.

A conversation *is* a ``lessons`` row (``mode = general_chat | topic_learning``)
with ``session_metadata.conversation_kind = "mini_gpt"``. Its LangGraph thread
id is the conversation id, so the voice session reuses the existing
LangGraph memory + persistence stack instead of a second graph engine.

Responsibilities
----------------
* Create/return a voice session bound to a conversation (REST:
  ``POST /conversations/{id}/voice/sessions``).
* Load the student's long-term memory (mastery, misconceptions, preferences,
  observations) bounded and prompt-safe for the voice session instructions.
* Persist mid-conversation note captures (``note.capture`` tool) against the
  conversation as ``lesson_notes`` rows owned by the authenticated student.
* Write educationally-relevant memory (observations / mastery deltas) through
  the existing graph/memory layer, not a raw transcript dump.
* Finalize transcript + notes when a voice session ends.

Ownership: every row is scoped to the authenticated ``student_id``; the client
never supplies a student id.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import errors
from app.db.base import utcnow
from app.db.constants import LessonStatus, Speaker
from app.db.models import Lesson
from app.db.repositories import (
    create_note,
    fetch_transcript_entries,
    get_lesson,
    get_profile,
    get_transcript,
    list_notes_for_lesson,
)
from app.db.session import session_scope
from app.graph import service as graph_service
from app.graph.memory import (
    record_observation,
    retrieve_student_memory,
    update_mastery,
)
from app.graph.state import (
    CONVERSATION_MODE_GENERAL_CHAT,
    CONVERSATION_MODE_TOPIC_LEARNING,
    normalize_conversation_mode,
    teaching_state,
)
from app.lessons.transcripts import append_transcript_entry
from app.contracts.mappers import note_to_summary

logger = logging.getLogger(__name__)

VOICE_SESSION_STATUSES = frozenset({"active", "ended"})

# Note kinds the voice model may emit through the note.capture tool.
VOICE_NOTE_KINDS = frozenset(
    {"key_fact", "definition", "step", "correction", "action_item", "observation"}
)

# Note kinds that also count as educational evidence for the memory layer.
MEMORY_NOTE_KINDS = frozenset({"correction", "action_item", "observation", "definition"})

NOTE_MAX_TITLE = 200
NOTE_MAX_BODY = 4000


@dataclass
class VoiceSession:
    session_id: str
    conversation_id: str
    thread_id: str
    conversation_mode: str
    course_title: str | None
    topic_title: str | None
    subject: str | None
    ws_path: str


async def require_conversation_owner(
    db: AsyncSession, conversation_id: str, student_id: str
) -> Lesson:
    """Load a MiniGPT conversation enforcing student ownership."""
    lesson = await db.get(Lesson, conversation_id)
    if lesson is None:
        raise errors.not_found("Conversation not found")
    meta = lesson.session_metadata or {}
    if meta.get("conversation_kind") != "mini_gpt":
        raise errors.not_found("Conversation not found")
    if lesson.student_id != student_id:
        raise errors.forbidden("Conversation belongs to another student")
    return lesson


async def _ensure_graph_thread(
    db: AsyncSession, lesson: Lesson
) -> dict[str, Any] | None:
    """Ensure the LangGraph thread for the conversation exists (idempotent).

    topic_learning conversations initialise their plan at creation; general
    chat conversations get a lightweight graph state so memory + checkpoints
    have a stable thread_id == conversation id.
    """
    mode = normalize_conversation_mode(lesson.mode)
    if mode == CONVERSATION_MODE_TOPIC_LEARNING:
        state = await graph_service.load_lesson_state(lesson.id)
        if state is None:
            result = await graph_service.start_lesson(db, lesson)
            state = result.get("state", {})
        return state
    # General chat: no lesson plan, but ensure a checkpoint exists so the
    # voice session has a stable LangGraph thread for memory/checkpoints.
    state = await graph_service.load_lesson_state(lesson.id)
    if state is None:
        try:
            state = await graph_service.start_lesson(db, lesson)
            state = state.get("state", {})
        except Exception:  # pragma: no cover - best effort thread seed
            logger.warning(
                "could not seed graph thread for general chat %s", lesson.id,
                exc_info=True,
            )
            state = None
    return state


async def create_voice_session(
    db: AsyncSession,
    student_id: str,
    conversation_id: str,
    *,
    ws_path: str,
) -> VoiceSession:
    """Create/return a voice session bound to the conversation."""
    lesson = await require_conversation_owner(db, conversation_id, student_id)
    mode = normalize_conversation_mode(lesson.mode)

    # Touch lifecycle so the conversation shows recent activity.
    lesson.last_activity_at = utcnow()
    if lesson.status in {LessonStatus.COMPLETED, LessonStatus.ABANDONED}:
        # A finished conversation can start a new voice session; reopen it.
        lesson.status = LessonStatus.LIVE
        lesson.ended_at = None
    await db.flush()

    state = await _ensure_graph_thread(db, lesson)
    teaching = teaching_state(state) if isinstance(state, dict) else {}
    plan = (state or {}).get("plan") or {}

    # Compressed, prompt-safe memory snapshot for the voice instructions.
    memory = await retrieve_student_memory(
        db,
        student_id=student_id,
        subject=lesson.subject or lesson.course_title or "General Studies",
    )

    session_id = uuid.uuid4().hex
    return VoiceSession(
        session_id=session_id,
        conversation_id=conversation_id,
        thread_id=conversation_id,
        conversation_mode=mode,
        course_title=lesson.course_title,
        topic_title=lesson.topic_title or lesson.topic,
        subject=lesson.subject,
        ws_path=ws_path,
    )


async def capture_note(
    db: AsyncSession,
    *,
    conversation_id: str,
    student_id: str,
    title: str,
    body: str,
    kind: str = "key_fact",
    concept: str | None = None,
) -> dict[str, Any]:
    """Persist one mid-conversation note candidate as a ready lesson note.

    Also writes educational memory (observation / mastery) when the note kind
    signals a teachable moment, so LangGraph memory is updated from the voice
    session and not only the raw transcript.
    """
    lesson = await require_conversation_owner(db, conversation_id, student_id)
    if kind not in VOICE_NOTE_KINDS:
        kind = "key_fact"
    title = (title or "").strip()[:NOTE_MAX_TITLE] or "Voice note"
    body = (body or "").strip()[:NOTE_MAX_BODY]
    if not body:
        raise errors.invalid_arguments("note body is required")

    transcript = await get_transcript(db, conversation_id)
    entries = await fetch_transcript_entries(db, conversation_id) if transcript else []

    note = await create_note(
        db,
        lesson=lesson,
        title=title,
        source_transcript_id=transcript.id if transcript is not None else None,
        status="ready",
    )
    note.content_markdown = body
    note.sections = [{"heading": title, "body": body}]
    note.subject = lesson.subject
    note.generated_by = "voice:note_capture"
    note.updated_at = __import__("app.db.base", fromlist=["utcnow"]).utcnow()  # noqa: WPS501
    db.add(note)
    await db.flush()

    memory_writes: list[str] = []
    subject = lesson.subject or lesson.course_title or "General Studies"
    concept = (concept or "").strip()[:240]
    if kind in MEMORY_NOTE_KINDS and concept:
        observation_text = f"Voice note ({kind}): {body[:300]}"
        obs = await record_observation(
            db,
            student_id=student_id,
            lesson_id=conversation_id,
            subject=subject,
            concept=concept,
            observation=observation_text,
            kind="observation",
        )
        if obs is not None:
            memory_writes.append("observation")
        # Corrections and difficulty notes are mastery evidence; key facts and
        # steps are not graded, so they only surface as observations.
        if kind in {"correction", "action_item", "difficulty"}:
            await update_mastery(
                db,
                student_id=student_id,
                subject=subject,
                concept=concept,
                correct=None,
                misconception=(
                    f"Voice-session {kind}" if kind == "correction" else None
                ),
            )
            memory_writes.append("mastery")

    await db.commit()
    logger.info(
        "voice note captured conversation=%s note_id=%s kind=%s memory=%s",
        conversation_id,
        note.id,
        kind,
        memory_writes,
    )
    return {
        "ok": True,
        "note_id": note.id,
        "status": note.status,
        "kind": kind,
        "concept": concept or None,
        "memory_writes": memory_writes,
    }


async def list_voice_notes(
    db: AsyncSession, conversation_id: str, student_id: str
) -> list[dict[str, Any]]:
    """List notes captured for a conversation (ownership enforced by caller)."""
    lesson = await require_conversation_owner(db, conversation_id, student_id)
    notes = await list_notes_for_lesson(db, conversation_id)
    return [note_to_summary(note).model_dump() for note in notes]


async def finalize_voice_session(
    db: AsyncSession,
    *,
    conversation_id: str,
    student_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Mark a voice session ended and flush transcript + note materialization.

    Transcript entries are already persisted as they arrive; this endpoint
    makes the end observable, touches lesson activity, and returns the notes
    captured during the session so the client can surface them.
    """
    lesson = await require_conversation_owner(db, conversation_id, student_id)
    lesson.last_activity_at = utcnow()
    await db.flush()

    notes = await list_notes_for_lesson(db, conversation_id)
    voice_notes = [
        n for n in notes if (n.generated_by or "").startswith("voice:")
    ]
    return {
        "ok": True,
        "conversation_id": conversation_id,
        "thread_id": conversation_id,
        "reason": reason or "student",
        "status": "ended",
        "notes": [note_to_summary(n).model_dump() for n in voice_notes],
        "note_count": len(voice_notes),
    }


__all__ = [
    "VoiceSession",
    "VOICE_NOTE_KINDS",
    "create_voice_session",
    "capture_note",
    "list_voice_notes",
    "finalize_voice_session",
    "require_conversation_owner",
]
