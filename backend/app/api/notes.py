"""Structured notes, their study materials, and note CRUD.

Notes are owned by ``student_id``; a note may reference a source lesson or be
authored standalone. Flashcards and quiz attempts stay linked to the note (or
to the note's source session) so the study workflow is connected end to end.
"""
from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.contracts import dtos
from app.contracts.mappers import note_to_detail, note_to_summary
from app.flashcards.mappers import set_to_summary
from app.core import errors
from app.core.deps import CurrentStudent, DbSession, require_lesson_owner
from app.db import repositories
from app.db.models import LessonNote, QuizAttempt
from app.notes import service as notes_service

router = APIRouter(prefix="/notes", tags=["notes"])


async def _owned_note(db, note_id: str, student_id: str) -> LessonNote:
    note = await repositories.get_note(db, note_id)
    if note is None:
        raise errors.not_found("Note not found")
    if note.student_id != student_id:
        raise errors.forbidden("Note belongs to another student")
    return note


def _attempt_summary(attempt: QuizAttempt) -> dtos.QuizAttemptSummary:
    return dtos.QuizAttemptSummary(
        id=attempt.id,
        topic=attempt.topic,
        subject=attempt.subject,
        status=attempt.status,
        total_questions=int(attempt.total_questions or 0),
        correct_answers=int(attempt.correct_answers or 0),
        percentage=int(attempt.percentage or 0),
        created_at=attempt.created_at,
        submitted_at=attempt.submitted_at,
    )


@router.get("", response_model=dtos.NotesListResponse)
async def list_notes(
    student: CurrentStudent,
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dtos.NotesListResponse:
    notes, total = await repositories.list_notes_for_student(
        db, student.id, limit=limit, offset=offset
    )
    return dtos.NotesListResponse(
        items=[note_to_summary(note) for note in notes],
        total=int(total),
        limit=int(limit),
        offset=int(offset),
    )


@router.post("", response_model=dtos.NoteDetail)
async def create_note(
    payload: dtos.CreateNoteRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.NoteDetail:
    """Create a note directly (optionally linked to an owned session)."""
    if payload.lesson_id:
        await require_lesson_owner(payload.lesson_id, student, db)
    note = await notes_service.create_manual_note(
        db,
        student_id=student.id,
        title=payload.title,
        content_markdown=payload.content_markdown,
        subject=payload.subject,
        lesson_id=payload.lesson_id,
    )
    return note_to_detail(note)


@router.post("/generate", response_model=dtos.NoteDetail)
async def generate_note(
    payload: dtos.GenerateNoteRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.NoteDetail:
    """Generate a full structured note with AI from a title/topic."""
    note = await notes_service.generate_manual_note(
        db,
        student_id=student.id,
        title=payload.title,
        topic=payload.topic or payload.title,
        subject=payload.subject,
        learning_level=payload.learning_level,
    )
    return note_to_detail(note)


@router.get("/{note_id}", response_model=dtos.NoteDetail)
async def get_note(
    note_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.NoteDetail:
    note = await _owned_note(db, note_id, student.id)
    return note_to_detail(note)


@router.patch("/{note_id}", response_model=dtos.NoteDetail)
async def update_note(
    note_id: str,
    payload: dtos.UpdateNoteRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.NoteDetail:
    note = await _owned_note(db, note_id, student.id)
    note = await notes_service.update_note(
        db,
        note,
        title=payload.title,
        content_markdown=payload.content_markdown,
        subject=payload.subject,
    )
    return note_to_detail(note)


@router.delete("/{note_id}", status_code=204)
async def delete_note(
    note_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> None:
    """Delete one note; linked decks/attempts are kept (their FK is set null)."""
    note = await _owned_note(db, note_id, student.id)
    await notes_service.delete_note(db, note)


@router.get("/{note_id}/flashcards", response_model=dtos.FlashcardSetListResponse)
async def note_flashcards(
    note_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.FlashcardSetListResponse:
    note = await _owned_note(db, note_id, student.id)
    sets = await notes_service.flashcard_sets_for_note(db, note)
    items: list[dtos.FlashcardSetSummary] = []
    for flashcard_set in sets:
        cards = await repositories.list_flashcards_in_set(db, flashcard_set.id)
        items.append(set_to_summary(flashcard_set, flashcard_count=len(cards)))
    return dtos.FlashcardSetListResponse(
        items=items, total=len(items), limit=len(items) or 50, offset=0
    )


@router.get("/{note_id}/quiz-attempts", response_model=dtos.QuizAttemptListResponse)
async def note_quiz_attempts(
    note_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.QuizAttemptListResponse:
    note = await _owned_note(db, note_id, student.id)
    attempts = await notes_service.quiz_attempts_for_note(db, note)
    items = [_attempt_summary(attempt) for attempt in attempts]
    return dtos.QuizAttemptListResponse(items=items, total=len(items))


@router.get(
    "/{note_id}/quiz-attempts/{attempt_id}",
    response_model=dtos.QuizAttemptDetail,
)
async def note_quiz_attempt(
    note_id: str,
    attempt_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dtos.QuizAttemptDetail:
    await _owned_note(db, note_id, student.id)
    attempt = (
        await db.execute(
            select(QuizAttempt).where(
                QuizAttempt.id == attempt_id,
                QuizAttempt.student_id == student.id,
            )
        )
    ).scalar_one_or_none()
    if attempt is None:
        raise errors.not_found("Quiz attempt not found")
    questions = list(attempt.questions or [])
    if attempt.status != "submitted":
        # Never leak the answer key before the student submits.
        questions = [
            {**question, "correct_index": None, "explanation": None}
            if isinstance(question, dict) else question
            for question in questions
        ]
    return dtos.QuizAttemptDetail(
        **_attempt_summary(attempt).model_dump(),
        questions=questions,
        answers=list(attempt.answers or []),
        time_taken_seconds=int(attempt.time_taken_seconds or 0),
        class_level=attempt.class_level,
        lesson_id=attempt.lesson_id,
        note_id=attempt.note_id,
    )
