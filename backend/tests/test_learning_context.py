"""Optional lesson description: AI helper, persistence, tutor context."""
from __future__ import annotations


async def test_learning_context_endpoint_returns_topic_specific_brief(
    client, seeded_student, auth_headers
):
    response = await client.post(
        "/api/v1/ai/learning-context",
        json={"topic": "Photosynthesis", "learning_level": "beginner"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    description = response.json()["description"]
    assert "photosynthesis" in description.lower()
    assert len(description) >= 40


async def test_learning_context_requires_auth(client):
    response = await client.post(
        "/api/v1/ai/learning-context",
        json={"topic": "Photosynthesis"},
    )
    assert response.status_code == 401


async def test_lesson_description_is_persisted(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(
        seeded_student,
        description="Focus on intuition before formulas.",
    )
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == "Focus on intuition before formulas."


def test_teacher_instructions_include_learning_description():
    from app.realtime.hub import _teacher_instructions

    instructions = _teacher_instructions(
        {"topic": "Calculus", "learning_level": "beginner"},
        learning_description="Emphasise visual intuition before derivatives.",
    )
    assert "Emphasise visual intuition before derivatives." in instructions


async def test_flashcard_generation_accepts_description(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(seeded_student, topic="Cell biology")
    response = await client.post(
        f"/api/v1/lessons/{lesson['id']}/flashcards/generate",
        json={
            "topic": "Cell biology",
            "description": "Emphasise the difference between mitosis and meiosis.",
            "card_count": 12,
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == (
            "Emphasise the difference between mitosis and meiosis."
        )


async def test_quiz_generation_accepts_description(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(seeded_student, topic="Cell biology")
    response = await client.post(
        f"/api/v1/lessons/{lesson['id']}/quiz/generate",
        json={
            "topic": "Cell biology",
            "question_count": 5,
            "duration_minutes": 5,
            "description": "Focus on the stages of mitosis.",
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    assert response.json()["questions"]
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == "Focus on the stages of mitosis."


def test_generation_prompt_includes_learning_context():
    from types import SimpleNamespace

    from app.config import get_settings
    from app.contracts import dtos
    from app.flashcards.context import FlashcardContext
    from app.flashcards.generator import _build_user_prompt

    context = FlashcardContext(
        lesson=SimpleNamespace(learning_description="Explain osmosis visually."),
        plan=dtos.LessonPlan(objectives=["Understand osmosis"]),
        transcript=[],
        board_elements=[
            {
                "element_id": "e1",
                "type": "write_text",
                "payload": {"text": "Osmosis moves water across a membrane"},
            }
        ],
    )
    prompt = _build_user_prompt(
        context, get_settings(), "Osmosis", "Biology", "high_school", 5
    )
    assert "Explain osmosis visually." in prompt
    assert "Osmosis moves water across a membrane" in prompt
