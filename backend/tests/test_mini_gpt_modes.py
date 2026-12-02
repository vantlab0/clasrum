"""MiniGPT two modes: correct system prompt selection; no client system prompt;
mode never inferred from content; modes independent."""
from __future__ import annotations

from app.graph.prompts import (
    MINI_GPT_GENERAL_CHAT_PROMPT,
    MINI_GPT_TOPIC_LEARNING_PROMPT,
    mini_gpt_system_prompt,
)


def test_general_chat_uses_general_prompt_not_lecturer():
    p = mini_gpt_system_prompt(conversation_mode="general_chat")
    assert "GENERAL CHAT" in p
    assert "NOT automatically a lecturer" in p
    assert "Do NOT automatically generate lesson plans" in p
    assert "TEACH ONE small concept" not in p
    assert p != mini_gpt_system_prompt(conversation_mode="topic_learning", course_title="C", topic_title="T")


def test_topic_learning_uses_topic_prompt_with_context():
    p = mini_gpt_system_prompt(
        conversation_mode="topic_learning",
        course_title="Calculus", topic_title="Limits",
        lesson_plan={"objectives": ["o"], "concepts": [{"id": "c1", "title": "X", "order": 1}],
                     "prerequisites": ["pre"], "completion_criteria": ["done"]},
        student_memory={"misconceptions": [], "mastery": [{"concept": "X", "misconceptions": ["m"]}]},
    )
    assert "TOPIC LEARNING" in p
    assert "Calculus" in p and "Limits" in p
    assert "ONE small concept" in p
    assert "patient" in p.lower()
    assert "misconception" in p.lower()
    assert "assessment" in p  # hidden assessment block protocol


def test_prompts_are_distinct_constants():
    assert MINI_GPT_GENERAL_CHAT_PROMPT != MINI_GPT_TOPIC_LEARNING_PROMPT


def test_unknown_mode_defaults_to_general():
    p = mini_gpt_system_prompt(conversation_mode="something_else")
    assert "GENERAL CHAT" in p
