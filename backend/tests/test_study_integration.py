"""Notes workspace, note-linked materials and persisted quiz attempts."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import LessonFlashcard, LessonFlashcardSet, QuizAttempt
from app.db.session import session_scope


async def test_standalone_note_crud(client, seeded_student, auth_headers) -> None:
    headers = auth_headers(seeded_student)
    created = await client.post(
        "/api/v1/notes",
        json={"title": "Newton's laws", "content_markdown": "F = ma"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["lesson_id"] is None
    note_id = body["id"]

    updated = await client.patch(
        f"/api/v1/notes/{note_id}",
        json={"title": "  Laws of motion ", "content_markdown": "F = m a"},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "Laws of motion"
    assert updated.json()["content_markdown"] == "F = m a"

    fetched = await client.get(f"/api/v1/notes/{note_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Laws of motion"

    deleted = await client.delete(f"/api/v1/notes/{note_id}", headers=headers)
    assert deleted.status_code == 204
    assert (await client.get(f"/api/v1/notes/{note_id}", headers=headers)).status_code == 404


async def test_linked_note_requires_lesson_ownership(
    client, seeded_student, other_student, auth_headers, make_lesson
) -> None:
    foreign = await make_lesson(other_student)
    denied = await client.post(
        "/api/v1/notes",
        json={"title": "Sneaky", "lesson_id": foreign["id"]},
        headers=auth_headers(seeded_student),
    )
    assert denied.status_code == 403

    mine = await make_lesson(seeded_student)
    allowed = await client.post(
        "/api/v1/notes",
        json={"title": "Mine", "lesson_id": mine["id"]},
        headers=auth_headers(seeded_student),
    )
    assert allowed.status_code == 200
    assert allowed.json()["lesson_id"] == mine["id"]


async def test_note_materials_and_delete_keeps_study_records(
    client, seeded_student, auth_headers, make_lesson
) -> None:
    lesson = await make_lesson(seeded_student)
    created = await client.post(
        "/api/v1/notes",
        json={"title": "Session note", "lesson_id": lesson["id"]},
        headers=auth_headers(seeded_student),
    )
    note_id = created.json()["id"]

    async with session_scope() as db:
        deck = LessonFlashcardSet(
            lesson_id=lesson["id"], note_id=note_id, topic="Newton",
            status="ready", generated_by="test",
        )
        db.add(deck)
        await db.flush()
        db.add(LessonFlashcard(
            flashcard_set_id=deck.id, question="Q", answer="A", order=0,
        ))
        attempt = QuizAttempt(
            student_id=seeded_student["id"], lesson_id=lesson["id"],
            note_id=note_id, topic="Newton", status="ready",
            questions=[{"question": "Q", "options": ["A", "B"], "correct_index": 0}],
            answers=[], total_questions=1,
        )
        db.add(attempt)
        await db.flush()
        deck_id, attempt_id = deck.id, attempt.id

    decks = await client.get(
        f"/api/v1/notes/{note_id}/flashcards", headers=auth_headers(seeded_student)
    )
    assert decks.status_code == 200
    assert [item["id"] for item in decks.json()["items"]] == [deck_id]
    assert decks.json()["items"][0]["flashcard_count"] == 1

    attempts = await client.get(
        f"/api/v1/notes/{note_id}/quiz-attempts", headers=auth_headers(seeded_student)
    )
    assert attempts.status_code == 200
    assert [item["id"] for item in attempts.json()["items"]] == [attempt_id]

    deleted = await client.delete(
        f"/api/v1/notes/{note_id}", headers=auth_headers(seeded_student)
    )
    assert deleted.status_code == 204
    async with session_scope() as db:
        kept_deck = await db.get(LessonFlashcardSet, deck_id)
        kept_attempt = await db.get(QuizAttempt, attempt_id)
    assert kept_deck is not None and kept_deck.note_id is None
    assert kept_attempt is not None and kept_attempt.note_id is None


async def test_quiz_attempt_persists_and_grades_exactly(
    client, seeded_student, auth_headers, make_lesson, monkeypatch
) -> None:
    from app.quiz import generator as quiz_generator

    async def fake_generate(context, settings, *, topic, subject, class_level, question_count):
        return [
            {
                "question": "What is 2 + 2?",
                "correct_answer": "4",
                "distractors": ["3", "5", "6"],
                "explanation": "Two plus two is four.",
            },
            {
                "question": "What is 3 x 3?",
                "correct_answer": "9",
                "distractors": ["6", "8", "12"],
                "explanation": "Three times three is nine.",
            },
        ]

    monkeypatch.setattr(quiz_generator, "generate", fake_generate)
    lesson = await make_lesson(seeded_student)
    headers = auth_headers(seeded_student)
    note = await client.post(
        "/api/v1/notes",
        json={"title": "Arithmetic", "lesson_id": lesson["id"]},
        headers=headers,
    )
    note_id = note.json()["id"]

    generated = await client.post(
        f"/api/v1/lessons/{lesson['id']}/quiz/generate",
        json={
            "topic": "Arithmetic", "question_count": 2,
            "save_attempt": True, "note_id": note_id,
        },
        headers=headers,
    )
    assert generated.status_code == 200, generated.text
    body = generated.json()
    attempt_id = body["attempt_id"]
    assert attempt_id
    questions = body["questions"]
    correct = questions[0]["correct_index"]
    wrong = (questions[1]["correct_index"] + 1) % len(questions[1]["options"])

    graded = await client.post(
        f"/api/v1/lessons/{lesson['id']}/quiz/results",
        json={
            "question_indices": [0, 1],
            "selected_options": [correct, wrong],
            "time_taken_seconds": 42,
            "attempt_id": attempt_id,
        },
        headers=headers,
    )
    assert graded.status_code == 200, graded.text
    result = graded.json()
    assert result["percentage"] == 50
    assert result["correct_answers"] == 1
    assert result["per_question"][0]["is_correct"] is True
    assert result["per_question"][1]["is_correct"] is False
    assert result["per_question"][0]["explanation"]

    detail = await client.get(
        f"/api/v1/notes/{note_id}/quiz-attempts/{attempt_id}", headers=headers
    )
    assert detail.status_code == 200
    assert detail.json()["status"] == "submitted"
    assert detail.json()["answers"]


async def test_unsubmitted_attempt_hides_the_answer_key(
    client, seeded_student, auth_headers, make_lesson, monkeypatch
) -> None:
    from app.quiz import generator as quiz_generator

    async def fake_generate(context, settings, *, topic, subject, class_level, question_count):
        return [{"question": "Q?", "correct_answer": "A",
                 "distractors": ["B", "C", "D"], "explanation": "because A"}]

    monkeypatch.setattr(quiz_generator, "generate", fake_generate)
    lesson = await make_lesson(seeded_student)
    headers = auth_headers(seeded_student)
    note = await client.post(
        "/api/v1/notes", json={"title": "Numbers", "lesson_id": lesson["id"]}, headers=headers
    )
    generated = await client.post(
        f"/api/v1/lessons/{lesson['id']}/quiz/generate",
        json={"topic": "Numbers", "question_count": 1, "save_attempt": True,
              "note_id": note.json()["id"]},
        headers=headers,
    )
    assert generated.status_code == 200, generated.text
    attempt_id = generated.json()["attempt_id"]
    detail = await client.get(
        f"/api/v1/notes/{note.json()['id']}/quiz-attempts/{attempt_id}", headers=headers
    )
    assert detail.status_code == 200
    question = detail.json()["questions"][0]
    assert question["correct_index"] is None
    assert question["explanation"] is None
