"""Classwork lifecycle + backend-verified answer evaluation (pure + graph)."""
from __future__ import annotations

import pytest

from app.db.session import session_scope
from app.graph import service as graph_service
from app.graph.answer_eval import (
    numeric_equivalence,
    resolve_verdict,
    safe_numeric_eval,
    weighted_understanding,
)


def test_safe_numeric_eval_whitelist():
    assert safe_numeric_eval("1/2") == 0.5
    assert safe_numeric_eval(r"\(\frac{1}{2}\)") == 0.5
    assert safe_numeric_eval("2^3 + 1") == 9.0
    assert safe_numeric_eval("sqrt(16)") == 4.0
    assert safe_numeric_eval("50%") == 0.5
    assert safe_numeric_eval("__import__('os').system('x')") is None
    assert safe_numeric_eval("x + 1") is None
    assert safe_numeric_eval("hello world") is None
    assert safe_numeric_eval("1/0") is None


def test_numeric_equivalence_and_resolve_override():
    assert numeric_equivalence("1/2", "0.5") is True
    assert numeric_equivalence("6", "5") is False
    assert numeric_equivalence("Paris", "London") is None
    # Backend arithmetic wins over a wrong model judgement.
    verdict, correct, checked = resolve_verdict(
        expected_answer="1/2", student_answer="0.5", verdict="incorrect", correct=False
    )
    assert (verdict, correct, checked) == ("correct", True, True)
    verdict, correct, checked = resolve_verdict(
        expected_answer="6", student_answer="5", verdict="correct", correct=True
    )
    assert (verdict, correct, checked) == ("incorrect", False, True)
    # Partial credit preserved when backend cannot verify equality direction.
    verdict, correct, checked = resolve_verdict(
        expected_answer="six", student_answer="5", verdict="partially_correct", correct=False
    )
    assert (verdict, correct, checked) == ("partially_correct", False, False)
    assert weighted_understanding(
        [{"verdict": "correct"}, {"verdict": "partially_correct"}, {"verdict": "incorrect"}]
    ) == 0.5


@pytest.mark.asyncio
async def test_classwork_lifecycle_with_backend_verification(seeded_student, make_lesson):
    lesson = await make_lesson(seeded_student, topic="Fractions")
    lesson_id = lesson["id"]

    async with session_scope() as db:
        state = await graph_service.start_classwork(
            db,
            lesson_id,
            title="Warm-up fractions",
            instructions="Answer each question by voice.",
            questions=[
                {"prompt": "What is 1/2 as a decimal?", "kind": "calculation", "expected_answer": "1/2"},
                {"prompt": "What is 3 + 3?", "kind": "calculation", "expected_answer": "6"},
            ],
        )
    classwork = state["classwork"]
    assert classwork["status"] == "active"
    assert classwork["current_index"] == 0
    assert len(classwork["items"]) == 2

    # Student still solving: incomplete submission does not evaluate/advance.
    async with session_scope() as db:
        state = await graph_service.submit_classwork_answer(
            db, lesson_id, student_answer="I am still working it out", verdict="incomplete", correct=False,
        )
    item = state["classwork"]["items"][0]
    assert item["status"] == "in_progress"
    assert state["classwork"]["current_index"] == 0

    # Advance blocked while current item unevaluated.
    async with session_scope() as db:
        state = await graph_service.advance_classwork(db, lesson_id)
    assert state["classwork"]["current_index"] == 0
    assert state["classwork"]["status"] == "active"

    # Correct numeric answer the model misjudged: backend equivalence wins.
    async with session_scope() as db:
        state = await graph_service.submit_classwork_answer(
            db, lesson_id, student_answer="0.5", verdict="incorrect", correct=False,
            feedback="Check again.",
        )
    item = state["classwork"]["items"][0]
    assert item["status"] == "evaluated"
    assert item["verdict"] == "correct" and item["correct"] is True

    async with session_scope() as db:
        state = await graph_service.advance_classwork(db, lesson_id)
    assert state["classwork"]["current_index"] == 1

    # Wrong numeric answer the model called correct: backend wins.
    async with session_scope() as db:
        state = await graph_service.submit_classwork_answer(
            db, lesson_id, student_answer="5", verdict="correct", correct=True,
            feedback="Looks right.",
        )
    item = state["classwork"]["items"][1]
    assert item["verdict"] == "incorrect" and item["correct"] is False
    assert state["weak_areas"], "incorrect classwork should flag a weak area"

    async with session_scope() as db:
        state = await graph_service.advance_classwork(db, lesson_id)
    assert state["classwork"]["status"] == "completed"

    # Survives reload (checkpoint state), verdicts persisted.
    loaded = await graph_service.load_lesson_state(lesson_id)
    assert loaded is not None
    assert loaded["classwork"]["status"] == "completed"
    verdicts = [r.get("verdict") for r in loaded["assessment_results"]]
    assert verdicts[-2:] == ["correct", "incorrect"]


@pytest.mark.asyncio
async def test_record_answer_partial_and_incomplete_verdicts(seeded_student, make_lesson):
    lesson = await make_lesson(seeded_student, topic="Fractions")
    lesson_id = lesson["id"]

    async with session_scope() as db:
        asked = await graph_service.ask_question(
            db, lesson_id, question="What is 1/2 as a decimal?", expected_answer="0.5",
        )
    question_id = (asked.get("pending_question") or {}).get("id")

    # Incomplete (still solving): no final result recorded, no penalty.
    async with session_scope() as db:
        state = await graph_service.record_answer(
            db, lesson_id, student_answer="halfway there", verdict="incomplete",
            question_id=question_id,
        )
    assert state["assessment_results"] == [] or all(
        r.get("verdict") != "incomplete" for r in state["assessment_results"]
    )
    assert state["recommended_action"] == "await_answer"

    # Partially correct reasoning: final result, half credit, weak area.
    async with session_scope() as db:
        state = await graph_service.record_answer(
            db, lesson_id,
            student_answer="0.4",
            verdict="partially_correct",
            correct=False,
            question_id=question_id,
            feedback="Right idea, arithmetic slip.",
        )
    latest = state["assessment_results"][-1]
    assert latest["verdict"] == "partially_correct"
    assert latest["correct"] is False
    assert state["understanding_score"] == 0.5
    assert state["weak_areas"]
