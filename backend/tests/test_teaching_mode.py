"""Setup-drawer teaching mode: solution-only vs detailed (with greeting)."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import Lesson, User
from app.db.session import session_scope
from app.realtime.hub import (
    LessonRealtimeHub,
    LessonSocket,
    _teacher_instructions,
    solution_mode_nudge,
)


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        return None


class FakeQwen:
    def __init__(self) -> None:
        self.prompt_texts: list[str] = []
        self.response_creates = 0

    async def connect(self, instructions: str, tools: list[dict]) -> None:
        return None

    async def append_audio(self, payload_b64: str) -> None:
        return None

    async def commit_audio(self) -> None:
        return None

    async def create_response(self) -> None:
        self.response_creates += 1

    async def cancel_response(self) -> None:
        return None

    async def function_call_output(self, call_id: str, output: str, **_kw) -> None:
        return None

    async def prompt_text(self, text: str) -> None:
        self.prompt_texts.append(text)
        self.response_creates += 1

    async def iterate(self):
        if False:
            yield {}
        return

    async def aclose(self) -> None:
        return None


_DETAIL = {
    "topic": "Fractions",
    "subject": "Mathematics",
    "learning_level": "beginner",
    "plan": {"concepts": [{"id": "c1", "title": "Meaning", "order": 1}]},
    "teaching_state": {"current_concept_id": "c1"},
}


def test_detailed_instructions_greet_named_student_first() -> None:
    text = _teacher_instructions(_DETAIL, student_display_name="Ada")
    assert "Greet first, once: 'Hello, Ada.'" in text
    assert "teach in detail" in text.lower()
    assert "SOLUTION ONLY" not in text
    assert "Never restate a written line" in text


def test_solution_only_instructions_question_first_no_intuition() -> None:
    text = _teacher_instructions(
        _DETAIL, student_display_name="Ada", teaching_mode="solution_only"
    )
    assert "Greet first, once: 'Hello, Ada.'" in text
    assert "MODE SOLUTION ONLY" in text
    assert "no intuition" in text.lower()
    assert "FIRST write the question/problem on the board" in text
    assert "maths/calculation" in text
    # Single-problem, time-boxed walkthrough instead of a full lesson.
    assert "ONE problem only" in text
    assert "about 5 minutes" in text
    assert "lesson_finish" in text
    assert "wait_for_student" in text


def test_greeting_without_known_name() -> None:
    text = _teacher_instructions(_DETAIL)
    assert "Greet first, once: 'Hello.'" in text


@pytest.mark.asyncio
async def test_create_lesson_stores_teaching_mode(client, seeded_student, auth_headers) -> None:
    response = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Solve for x",
            "learning_level": "high_school",
            "teaching_mode": "solution_only",
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    lesson_id = response.json()["id"]
    async with session_scope() as db:
        row = await db.get(Lesson, lesson_id)
        assert row is not None
        assert (row.session_metadata or {}).get("teaching_mode") == "solution_only"


@pytest.mark.asyncio
async def test_create_lesson_defaults_to_detailed(client, seeded_student, auth_headers) -> None:
    response = await client.post(
        "/api/v1/lessons",
        json={"topic": "Fractions basics", "learning_level": "beginner"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    lesson_id = response.json()["id"]
    async with session_scope() as db:
        row = await db.get(Lesson, lesson_id)
        assert row is not None
        assert (row.session_metadata or {}).get("teaching_mode") == "detailed"


@pytest.mark.asyncio
async def test_create_lesson_rejects_unknown_teaching_mode(
    client, seeded_student, auth_headers
) -> None:
    response = await client.post(
        "/api/v1/lessons",
        json={"topic": "Fractions basics", "teaching_mode": "turbo"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_solution_mode_initial_seed_writes_question_first() -> None:
    async with session_scope() as db:
        user = await db.get(User, "student-1")
        if user is None:
            user = User(id="student-1", email="s1@example.com", password_hash="x", display_name="Ada")
            db.add(user)
            await db.flush()
        lesson = Lesson(
            student_id=user.id,
            topic="Solve 2x + 3 = 11",
            subject="Mathematics",
            learning_level="beginner",
            duration_minutes=20,
            status="live",
            session_metadata={"teaching_mode": "solution_only"},
        )
        db.add(lesson)
        await db.flush()
        lesson_id = lesson.id

    hub = LessonRealtimeHub()
    qwen = FakeQwen()
    socket = LessonSocket(
        websocket=FakeWs(), lesson_id=lesson_id, student_id="student-1",
        lease_id="lease-1", qwen=qwen, student_display_name="Ada",
        teaching_mode="solution_only",
    )
    async with session_scope() as db:
        lesson_row = await db.get(Lesson, lesson_id)
        detail = {"topic": "Solve 2x + 3 = 11", "subject": "Mathematics",
                  "learning_level": "beginner", "plan": {}, "lesson_state": {}}
        await hub._maybe_start_initial_teaching(
            socket, lesson_row, detail, {"last_sequence": 0}, 0
        )
    assert len(qwen.prompt_texts) == 1
    prompt = qwen.prompt_texts[0]
    assert "SOLUTION-ONLY" in prompt
    assert "write the question/problem on the board" in prompt
    assert "No intuition" in prompt


def test_rollover_instructions_do_not_greet_again_and_carry_board_cursor() -> None:
    text = _teacher_instructions(
        _DETAIL,
        student_display_name="Ada",
        teaching_mode="solution_only",
        greet=False,
        board_cursor=[r"\int \frac{4x^2-3x}{x} dx", "Factor denominator"],
    )
    assert "do not greet again" in text.lower()
    assert "Greet first" not in text
    assert "Board so far" in text
    assert "Factor denominator" in text


def test_solution_mode_time_budget_nudges_once_then_final() -> None:
    socket = LessonSocket(
        websocket=FakeWs(), lesson_id="lesson-1", student_id="student-1",
        lease_id="lease-1", teaching_mode="solution_only",
    )
    socket.solution_budget_started_at = 100.0
    assert solution_mode_nudge(socket, 399.0) is None
    wrapup = solution_mode_nudge(socket, 401.0)
    assert wrapup is not None
    assert "5 minutes" in wrapup and "lesson_finish" in wrapup
    # Only once.
    assert solution_mode_nudge(socket, 420.0) is None
    final = solution_mode_nudge(socket, 461.0)
    assert final is not None and "Wrap up immediately" in final
    assert solution_mode_nudge(socket, 9999.0) is None


def test_solution_mode_nudge_only_for_solution_mode_and_unfinished() -> None:
    detailed = LessonSocket(
        websocket=FakeWs(), lesson_id="l", student_id="s", lease_id="x",
    )
    detailed.solution_budget_started_at = 0.0
    assert solution_mode_nudge(detailed, 10_000.0) is None
    finished = LessonSocket(
        websocket=FakeWs(), lesson_id="l", student_id="s", lease_id="x",
        teaching_mode="solution_only",
    )
    finished.solution_budget_started_at = 0.0
    finished.lesson_finished = True
    assert solution_mode_nudge(finished, 10_000.0) is None
