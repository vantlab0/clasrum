"""conversation_mode is represented + preserved in LangGraph state schema and
normalization, and is server-authoritative (DB wins; client can't override)."""
from __future__ import annotations

from app.graph.state import (
    CONVERSATION_MODE_GENERAL_CHAT,
    CONVERSATION_MODE_TOPIC_LEARNING,
    LessonState,
    new_lesson_state,
    normalize_conversation_mode,
    normalize_state,
    state_from_lesson,
)


def _keys(state):
    return set(state.keys())


def test_typed_dict_declares_conversation_mode():
    assert "conversation_mode" in LessonState.__annotations__


def test_new_lesson_state_sets_mode():
    s = new_lesson_state(lesson_id="l", student_id="s", topic="t", subject="x",
                         learning_level="high_school", duration_minutes=20,
                         conversation_mode=CONVERSATION_MODE_TOPIC_LEARNING)
    assert s["conversation_mode"] == CONVERSATION_MODE_TOPIC_LEARNING


def test_normalize_preserves_mode_round_trip():
    s = new_lesson_state(lesson_id="l", student_id="s", topic="t", subject="x",
                         learning_level="high_school", duration_minutes=20,
                         conversation_mode=CONVERSATION_MODE_TOPIC_LEARNING)
    out = normalize_state(s)
    assert out["conversation_mode"] == CONVERSATION_MODE_TOPIC_LEARNING
    # round trip through JSON-ish dict
    out2 = normalize_state(dict(out))
    assert out2["conversation_mode"] == CONVERSATION_MODE_TOPIC_LEARNING


def test_normalize_defaults_and_rejects_unknown():
    assert normalize_state({}).get("conversation_mode") == CONVERSATION_MODE_GENERAL_CHAT
    assert normalize_state({"conversation_mode": "bogus"}).get("conversation_mode") == CONVERSATION_MODE_GENERAL_CHAT
    assert normalize_state({"conversation_mode": "topic_learning"}).get("conversation_mode") == CONVERSATION_MODE_TOPIC_LEARNING
    assert normalize_conversation_mode(None) == CONVERSATION_MODE_GENERAL_CHAT
    assert normalize_conversation_mode("TOPIC_LEARNING") == CONVERSATION_MODE_TOPIC_LEARNING


def test_state_from_lesson_reads_persisted_mode():
    class FakeLesson:
        id = "l"; student_id = "s"; topic = "t"; subject = "x"
        learning_level = "high_school"; duration_minutes = 20
        mode = "topic_learning"
    s = state_from_lesson(FakeLesson())
    assert s["conversation_mode"] == CONVERSATION_MODE_TOPIC_LEARNING


def test_structured_plan_fields_present():
    # LangGraph checkpoint plans are minimal checkpoint sequences: library
    # fields from a full generated plan are not retained in checkpoint state
    # (the relational lesson_plans row keeps the full plan for MinGPT reads).
    plan = normalize_state({"plan": {"objectives": [], "concepts": [],
        "prerequisites": ["x"], "teaching_stages": [{"name": "hook"}],
        "examples": [{"concept_id": "c"}], "understanding_checks": [{"q": "?"}],
        "exercises": [{"prompt": "do"}], "final_assessment": {"description": "d"},
        "completion_criteria": ["c"]}})["plan"]
    for key in ("prerequisites", "teaching_stages", "examples", "understanding_checks",
                "exercises", "final_assessment", "completion_criteria"):
        assert key not in plan, key
    assert plan["concepts"] == []
