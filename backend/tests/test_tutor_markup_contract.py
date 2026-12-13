"""Live-tutor markup contract: instructions must match the board parser.

The board renders ``\\(...\\)`` / ``$$...$$`` math and ``**bold**`` /
``==highlight==`` emphasis. Both instruction entry points (the shared
teacher prompt and the realtime hub instructions actually used live)
must describe that markup so the tutor emits renderable text.
"""
from __future__ import annotations

from app.graph.prompts import build_teacher_system_prompt
from app.realtime.hub import _teacher_instructions


def _teacher_prompt() -> str:
    return build_teacher_system_prompt(
        lesson_id="lesson-1",
        topic="Quadratic equations",
        subject="Mathematics",
        learning_level="high_school",
        duration_minutes=30,
    )


def test_shared_prompt_documents_supported_markup() -> None:
    prompt = _teacher_prompt()
    assert "\\(" in prompt
    assert "$$" in prompt
    assert "**bold**" in prompt
    assert "==highlight==" in prompt
    # LaTeX is documented generically (paired delimiters); the long feature
    # list (roots/matrices/Greek/...) is intentionally not repeated per prompt.
    assert "Never invent tool names outside the provided tools." in prompt
    assert "fractions" not in prompt
    assert "Fractions" not in prompt


def test_live_hub_instructions_document_supported_markup() -> None:
    instructions = _teacher_instructions(
        {"topic": "Quadratic equations", "subject": "Mathematics", "learning_level": "high_school", "plan": {}}
    )
    assert "\\(" in instructions
    assert "$$" in instructions
    assert "**bold**" in instructions
    assert "==highlight==" in instructions
    assert "==highlight==" in instructions
    # bold=true is intentionally no longer a model-supplied knob (server defaults).
