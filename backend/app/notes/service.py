"""Notes service: consent-gated request, background generation, persistence.

Flow (docs/CONTRACTS.md §5):
``POST /lessons/{id}/notes/generate {consent: true}`` validates that a
transcript exists, creates a ``pending`` ``lesson_notes`` row and returns it
immediately; generation runs in a FastAPI background task with its own DB
session. Success flips the row to ``ready``; any failure flips it to ``failed``
with ``error`` while the transcript and board remain intact.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.contracts.mappers import plan_to_dto
from app.core import errors
from app.db.base import utcnow
from app.db.models import Lesson, LessonFlashcardSet, LessonNote, QuizAttempt
from app.db.repositories import (
    create_note,
    fetch_transcript_entries,
    get_lesson,
    get_lesson_plan,
    get_note,
    get_transcript,
    list_assessments,
    pending_note_for_lesson,
)
from app.db.session import session_scope
from app.notes.board_context import load_board_elements
from app.notes.generator import NoteContext, generate

logger = logging.getLogger(__name__)

MAX_ERROR_CHARS = 2000


def default_note_title(lesson: Lesson) -> str:
    return f"{lesson.topic} — Lesson Notes"


async def request_note_generation(
    db: AsyncSession, lesson: Lesson
) -> LessonNote:
    """Validate + create the pending note row (caller owns the transaction)."""
    entries = await fetch_transcript_entries(db, lesson.id)
    if not entries:
        raise errors.conflict(
            "This lesson has no transcript yet, so structured notes cannot be generated",
            details={"reason": "transcript_missing", "lesson_id": lesson.id},
        )
    existing_pending = await pending_note_for_lesson(db, lesson.id)
    if existing_pending is not None:
        return existing_pending
    transcript = await get_transcript(db, lesson.id)
    note = await create_note(
        db,
        lesson=lesson,
        title=default_note_title(lesson),
        source_transcript_id=transcript.id if transcript is not None else None,
        status="pending",
    )
    # The prompt has been answered by the student (consent given); do not ask
    # again when the lesson is resumed.
    lesson.notes_prompted = True
    lesson.updated_at = utcnow()
    await db.flush()
    return note


async def build_context(db: AsyncSession, note: LessonNote, lesson: Lesson) -> NoteContext:
    plan_row = await get_lesson_plan(db, lesson.id)
    return NoteContext(
        lesson=lesson,
        plan=plan_to_dto(plan_row),
        transcript=await fetch_transcript_entries(db, lesson.id),
        board_elements=await load_board_elements(db, lesson.id),
        assessments=await list_assessments(db, lesson.id),
    )


async def run_generation(note_id: str) -> None:
    """Background task: generate notes for ``note_id`` and persist the result.

    Never raises: a failure is recorded on the note row so the client can show
    a retry affordance without the process logging an unhandled task error.
    """
    settings = get_settings()
    generator_name = (
        f"openai:{settings.notes_model}"
        if settings.effective_notes_api_key
        else "offline:deterministic"
    )
    try:
        async with session_scope() as db:
            note = await get_note(db, note_id)
            if note is None or note.status != "pending":
                return
            lesson = await get_lesson(db, note.lesson_id)
            if lesson is None:
                note.status = "failed"
                note.error = "Lesson no longer exists"
                note.updated_at = utcnow()
                await db.flush()
                return
            try:
                context = await build_context(db, note, lesson)
                result = await generate(context, settings)
            except Exception as exc:  # noqa: BLE001 - persisted failure path
                logger.warning("notes generation failed for note %s: %s", note_id, exc)
                note.status = "failed"
                note.error = str(exc)[:MAX_ERROR_CHARS] or "notes generation failed"
                note.generated_by = generator_name
                note.updated_at = utcnow()
                await db.flush()
                return
            note.title = result.title
            note.status = "ready"
            note.content_markdown = result.content_markdown
            note.sections = result.note_sections()
            note.board_reference = result.board_reference_json()
            note.generated_by = result.generated_by
            note.error = None
            note.updated_at = utcnow()
            lesson.notes_prompted = True
            lesson.updated_at = utcnow()
            await db.flush()
            logger.info("notes generated for lesson %s (note %s)", lesson.id, note.id)
    except Exception:  # pragma: no cover - last-resort guard for background task
        logger.exception("notes generation task crashed for note %s", note_id)


__all__ = [
    "build_context",
    "default_note_title",
    "request_note_generation",
    "run_generation",
    "generate_manual_note",
]


# ---------------------------------------------------------------------------
# Manual notes + study-material relationships (Phase 3)
# ---------------------------------------------------------------------------


async def create_manual_note(
    db: AsyncSession,
    *,
    student_id: str,
    title: str,
    content_markdown: str | None = None,
    subject: str | None = None,
    lesson_id: str | None = None,
) -> LessonNote:
    """Create a note the student authored or one not tied to a transcript."""
    clean_title = (title or "").strip()[:500]
    if not clean_title:
        raise errors.invalid_arguments("note title is required")
    note = LessonNote(
        lesson_id=lesson_id,
        student_id=student_id,
        title=clean_title,
        subject=(subject or "").strip()[:120] or None,
        status="ready",
        content_markdown=content_markdown,
        sections=[],
        board_reference={},
        generated_by="manual",
    )
    db.add(note)
    await db.flush()
    return note


async def update_note(
    db: AsyncSession,
    note: LessonNote,
    *,
    title: str | None = None,
    content_markdown: str | None = None,
    subject: str | None = None,
) -> LessonNote:
    if title is not None:
        clean = title.strip()[:500]
        if not clean:
            raise errors.invalid_arguments("note title cannot be empty")
        note.title = clean
    if content_markdown is not None:
        note.content_markdown = content_markdown
    if subject is not None:
        note.subject = subject.strip()[:120] or None
    note.updated_at = utcnow()
    await db.flush()
    return note


async def delete_note(db: AsyncSession, note: LessonNote) -> None:
    """Delete one note. Linked decks/attempts keep existing (FKs set null)."""
    await db.delete(note)
    await db.flush()


async def flashcard_sets_for_note(
    db: AsyncSession, note: LessonNote
) -> list[LessonFlashcardSet]:
    from sqlalchemy import or_, select

    from app.db.models import LessonFlashcardSet

    conditions = [LessonFlashcardSet.note_id == note.id]
    if note.lesson_id:
        conditions.append(LessonFlashcardSet.lesson_id == note.lesson_id)
    return list(
        (
            await db.execute(
                select(LessonFlashcardSet)
                .where(or_(*conditions))
                .order_by(LessonFlashcardSet.created_at.desc())
            )
        ).scalars().all()
    )


async def quiz_attempts_for_note(db: AsyncSession, note: LessonNote) -> list[QuizAttempt]:
    from sqlalchemy import or_, select

    from app.db.models import QuizAttempt

    conditions = [QuizAttempt.note_id == note.id]
    if note.lesson_id:
        conditions.append(QuizAttempt.lesson_id == note.lesson_id)
    return list(
        (
            await db.execute(
                select(QuizAttempt)
                .where(or_(*conditions))
                .order_by(QuizAttempt.created_at.desc())
            )
        ).scalars().all()
    )


async def generate_manual_note(
    db: AsyncSession,
    *,
    student_id: str,
    title: str,
    topic: str,
    subject: str | None = None,
    learning_level: str | None = None,
) -> LessonNote:
    """Generate a standalone AI note (not tied to a lesson transcript)."""
    clean_title = (title or "").strip()[:500]
    clean_topic = (topic or clean_title).strip()[:2000]
    if not clean_title:
        raise errors.invalid_arguments("note title is required")

    settings = get_settings()
    api_key = settings.effective_notes_api_key
    model = settings.notes_model
    content_markdown = f"# {clean_title}\n\n_Generating content failed; please try again._"
    sections: list[dict[str, Any]] = []
    generated_by = "manual"

    if api_key:
        prompt = f"""Create a complete, well-formatted study note.

Title: {clean_title}
Topic: {clean_topic}
Subject: {subject or 'General'}
Level: {learning_level or 'high_school'}

Return STRICT JSON with keys:
- title: string
- sections: array of {{"heading": string, "body": string, "latex": string|null}}
- content_markdown: string (full markdown)

Rules:
- Make it detailed and educational (not a summary stub).
- Use clear headings and short paragraphs.
- Include bullet points where useful.
- Include at least one markdown table when relevant.
- Include LaTeX where helpful: inline as \\( ... \\) and block as $$ ... $$.
- Include 1-3 relevant educational illustrations as markdown images using:
  ![descriptive alt](https://image.pollinations.ai/prompt/<url-encoded-description>?width=1024&height=640&nologo=true)
- Keep it factual and well structured.
- content_markdown must contain the full note."""
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    f"{settings.notes_base_url.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "temperature": 0.4,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": "You write excellent structured study notes. Return only valid JSON."},
                            {"role": "user", "content": prompt},
                        ],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                raw = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or "{}"
                parsed = json.loads(raw)
                clean_title = str(parsed.get("title") or clean_title)[:500]
                content_markdown = str(parsed.get("content_markdown") or content_markdown)
                raw_sections = parsed.get("sections") or []
                if isinstance(raw_sections, list):
                    for item in raw_sections[:30]:
                        if not isinstance(item, dict):
                            continue
                        heading = str(item.get("heading") or "").strip()[:160]
                        body = str(item.get("body") or "").strip()
                        latex = item.get("latex")
                        latex = str(latex).strip() if isinstance(latex, str) and latex.strip() else None
                        if heading or body or latex:
                            sections.append({"heading": heading, "body": body, "latex": latex})
                generated_by = f"ai:{model}"
        except Exception as exc:  # noqa: BLE001
            logger.warning("manual note generation failed: %s", exc)
            content_markdown = (
                f"# {clean_title}\n\n"
                f"{clean_topic}\n\n"
                "- Key point 1\n- Key point 2\n- Key point 3\n\n"
                "_AI generation was unavailable; you can edit this note._"
            )
            sections = [{"heading": "Overview", "body": clean_topic, "latex": None}]
            generated_by = "manual:fallback"
    else:
        content_markdown = (
            f"# {clean_title}\n\n"
            f"{clean_topic}\n\n"
            "## Key Points\n- Add your key points here.\n\n"
            "## Details\nWrite your explanation here.\n\n"
            "## Example\nAdd an example.\n"
        )
        sections = [
            {"heading": "Overview", "body": clean_topic, "latex": None},
            {"heading": "Key Points", "body": "- Point 1\n- Point 2\n- Point 3", "latex": None},
        ]
        generated_by = "manual:template"

    note = LessonNote(
        lesson_id=None,
        student_id=student_id,
        title=clean_title,
        subject=(subject or "").strip()[:120] or None,
        status="ready",
        content_markdown=content_markdown,
        sections=sections,
        board_reference={},
        generated_by=generated_by,
    )
    db.add(note)
    await db.flush()
    return note
