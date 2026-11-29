"""LangGraph lesson orchestration: state, persistence, planning, memory, prompts.

Public entry point used by the REST layer and the tool registry is
:mod:`app.graph.service`.
"""
from __future__ import annotations

from app.graph.checkpointing import (
    configured_kind,
    init_persistence,
    lesson_persistence,
    shutdown_persistence,
)
from app.graph.planner import (
    TEACHING_STAGES,
    generate_plan,
    infer_subject,
    pedagogy_for_lesson,
    stages_for_concept,
)
from app.graph.prompts import (
    ADAPTIVE_TEACHING_CYCLE,
    LECTURER_PERSONA,
    build_pedagogy_section,
    build_realtime_instructions,
    build_teacher_system_prompt,
)
from app.graph.state import (
    LessonPlan,
    LessonState,
    normalize_state,
    teaching_state,
)

__all__ = [
    "ADAPTIVE_TEACHING_CYCLE",
    "LECTURER_PERSONA",
    "LessonPlan",
    "LessonState",
    "TEACHING_STAGES",
    "build_pedagogy_section",
    "build_realtime_instructions",
    "build_teacher_system_prompt",
    "configured_kind",
    "generate_plan",
    "infer_subject",
    "init_persistence",
    "lesson_persistence",
    "normalize_state",
    "pedagogy_for_lesson",
    "shutdown_persistence",
    "stages_for_concept",
    "teaching_state",
]
