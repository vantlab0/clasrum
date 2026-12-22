"""Central teaching-profile registry: completeness, distinctness, fallbacks."""
from __future__ import annotations

from app.teaching_profiles import registry


def test_every_subject_and_methodology_resolves() -> None:
    assert len(registry.SUBJECTS) == 10
    for subject in registry.SUBJECTS:
        assert subject.methodologies, subject.code
        for method in subject.methodologies:
            profile = registry.resolve(subject.code, method.code)
            assert profile.id == f"{subject.code}.{method.code}"
            assert profile.version == registry.REGISTRY_VERSION
            assert profile.teaching_pattern
            assert profile.board_strategy
            assert profile.grok_delivery
            assert profile.assessment_policy


def test_mathematics_methodologies_are_genuinely_distinct() -> None:
    math = registry.SUBJECTS_BY_CODE["mathematics"]
    profiles = [registry.resolve("mathematics", m.code) for m in math.methodologies]
    assert len({p.id for p in profiles}) == len(profiles)
    assert len({p.board_strategy for p in profiles}) == len(profiles)
    assert len({p.teaching_pattern for p in profiles}) == len(profiles)
    steps = registry.resolve("mathematics", "step_by_step")
    applied = registry.resolve("mathematics", "real_world")
    assert steps.teaching_pattern != applied.teaching_pattern
    assert "interpret" in applied.teaching_pattern


def test_physics_biology_and_chemistry_patterns_differ() -> None:
    physics = registry.resolve("physics_engineering", "numerical")
    assert "units and check" in physics.teaching_pattern
    biology = registry.resolve("biology", "diagram_learning")
    assert "diagram" in biology.diagram_policy.lower()
    assert "calculation" not in biology.interaction_policy.lower()
    chemistry = registry.resolve("chemistry", "equations")
    assert "balance" in chemistry.teaching_pattern


def test_unknown_subject_or_methodology_falls_back_safely() -> None:
    fallback = registry.resolve("unknown_subject", "unknown_method")
    assert fallback.id in registry.PROFILES
    assert fallback.subject_category == "mathematics"
    subject_default = registry.resolve("history", "does_not_exist")
    assert subject_default.subject_category == "history"
    assert subject_default.id.startswith("history.")
    assert registry.resolve(None, None).id in registry.PROFILES


def test_legacy_lessons_restore_a_compatible_profile() -> None:
    assert registry.profile_for_lesson(None).id == registry.LEGACY_PROFILE_ID
    assert registry.profile_for_lesson({}).version == 0
    legacy = registry.LEGACY_PROFILE
    assert legacy.teaching_pattern


def test_profile_snapshot_is_versioned_and_immutable(monkeypatch) -> None:
    from dataclasses import replace

    metadata = registry.lesson_profile_metadata(
        "physics_engineering", "visual", "solve_question", "guided"
    )
    stored = metadata["teaching_profile"]
    assert stored["id"] == "physics_engineering.visual"
    assert stored["version"] == registry.REGISTRY_VERSION
    assert stored["objective"] == "solve_question"
    assert stored["objective_mode"] == "guided"
    snapshot = stored["snapshot"]
    assert snapshot["board_strategy"] == registry.resolve(
        "physics_engineering", "visual"
    ).board_strategy
    # Editing the live registry must not change an already-saved lesson.
    original_strategy = snapshot["board_strategy"]
    monkeypatch.setitem(
        registry.PROFILES,
        "physics_engineering.visual",
        replace(registry.PROFILES["physics_engineering.visual"], board_strategy="CHANGED"),
    )
    restored = registry.profile_for_lesson(metadata)
    assert restored.board_strategy == original_strategy
    assert restored.id == "physics_engineering.visual"


def test_objectives_are_independent_of_methodology() -> None:
    for subject in ("mathematics", "history", "literature"):
        for objective in registry.OBJECTIVES:
            metadata = registry.lesson_profile_metadata(
                subject, "conceptual" if subject == "mathematics" else None, objective
            )
            profile = registry.profile_for_lesson(metadata)
            resolved_objective, _ = registry.objective_for_lesson(metadata)
            assert resolved_objective == objective
            assert profile.subject_category == subject


def test_catalog_exposes_subjects_methodologies_and_objectives() -> None:
    data = registry.catalog()
    assert data["version"] == registry.REGISTRY_VERSION
    assert len(data["subjects"]) == 10
    assert {o["code"] for o in data["objectives"]} == {
        "learn_topic", "solve_question", "exam_prep"
    }
    solve = next(o for o in data["objectives"] if o["code"] == "solve_question")
    assert {m["code"] for m in solve["modes"]} == {
        "understand", "guided", "worked", "exam", "check"
    }


async def test_catalog_endpoint_exposes_only_display_metadata(
    client, seeded_student, auth_headers
) -> None:
    import json

    response = await client.get(
        "/api/v1/teaching-profiles", headers=auth_headers(seeded_student)
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["version"] == registry.REGISTRY_VERSION
    assert len(data["subjects"]) == 10
    assert {o["code"] for o in data["objectives"]} == {
        "learn_topic", "solve_question", "exam_prep"
    }
    raw = json.dumps(data)
    for private in ("board_strategy", "grok_delivery", "assessment_policy", "qwen_rules"):
        assert private not in raw


async def test_lesson_creation_persists_and_restores_the_snapshot(
    client, seeded_student, auth_headers
) -> None:
    from app.db.models import Lesson
    from app.db.session import session_scope

    created = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Newton's forces",
            "learning_level": "high_school",
            "duration_minutes": 20,
            "subject_category": "physics_engineering",
            "teaching_methodology": "visual",
            "lesson_objective": "solve_question",
            "objective_mode": "guided",
            "student_question": "Why does the normal force point up?",
        },
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text
    lesson_id = created.json()["id"]
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        metadata = dict(lesson.session_metadata or {})
    stored = metadata["teaching_profile"]
    assert stored["id"] == "physics_engineering.visual"
    assert stored["version"] == registry.REGISTRY_VERSION
    assert stored["objective"] == "solve_question"
    assert stored["objective_mode"] == "guided"
    assert stored["student_question"].startswith("Why does")
    restored = registry.profile_for_lesson(metadata)
    assert restored.id == "physics_engineering.visual"
    assert restored.board_strategy == registry.resolve(
        "physics_engineering", "visual"
    ).board_strategy
    assert registry.objective_for_lesson(metadata) == ("solve_question", "guided")


async def test_invalid_profile_ids_fall_back_without_crashing_creation(
    client, seeded_student, auth_headers
) -> None:
    from app.db.models import Lesson
    from app.db.session import session_scope

    created = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Anything",
            "learning_level": "high_school",
            "duration_minutes": 15,
            "subject_category": "not_a_subject",
            "teaching_methodology": "not_a_method",
            "lesson_objective": "not_an_objective",
            "objective_mode": "not_a_mode",
        },
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200, created.text
    async with session_scope() as db:
        lesson = await db.get(Lesson, created.json()["id"])
        stored = (lesson.session_metadata or {})["teaching_profile"]
    assert stored["id"] in registry.PROFILES
    assert stored["objective"] == "learn_topic"
    assert stored["objective_mode"] is None


def test_grok_instructions_are_methodology_specific() -> None:
    from app.voice.prompts import build_tutor_instructions

    steps = build_tutor_instructions(
        topic="Differentiate x squared",
        teaching_profile=registry.resolve("mathematics", "step_by_step"),
        lesson_objective="learn_topic",
    )
    applied = build_tutor_instructions(
        topic="Differentiate x squared",
        teaching_profile=registry.resolve("mathematics", "real_world"),
        lesson_objective="learn_topic",
    )
    assert "TEACHING METHODOLOGY" in steps
    assert "Step-by-step calculations" in steps
    assert "Real-world / applied mathematics" in applied
    assert steps != applied
    assert "never switch" in steps.lower()


def test_guided_objective_changes_grok_behaviour() -> None:
    from app.voice.prompts import build_tutor_instructions

    profile = registry.resolve("mathematics", "problem_solving")
    guided = build_tutor_instructions(
        topic="A hard integral", teaching_profile=profile,
        lesson_objective="solve_question", objective_mode="guided",
    )
    worked = build_tutor_instructions(
        topic="A hard integral", teaching_profile=profile,
        lesson_objective="solve_question", objective_mode="worked",
    )
    assert "ask before each major step" in guided.lower()
    assert "complete, structured worked solution" in worked.lower()
    assert guided != worked


async def _run_board_op(lesson_id: str, tool: str, payload: dict, profile):
    import json

    from app.board.service import BoardService
    from app.board.tools import BoardTools
    from app.db.session import session_scope

    tools = BoardTools(BoardService())
    token = registry.current_teaching_profile.set(profile)
    try:
        async with session_scope() as db:
            result = await tools.execute(db, lesson_id, tool, json.dumps(payload))
            events = await BoardService().get_events(db, lesson_id)
        return result, events
    finally:
        registry.current_teaching_profile.reset(token)


async def test_board_enforcement_blocks_restricted_equations(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    result, events = await _run_board_op(
        lesson["id"], "write_to_board",
        {"blocks": [{"kind": "equation", "latex": "x^2"}]},
        registry.resolve("history", "chronological"),
    )
    assert result["ok"] is False
    assert result["error"] == "methodology_restriction"
    assert events == []


async def test_board_enforcement_allows_equations_for_mathematics(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    result, events = await _run_board_op(
        lesson["id"], "write_to_board",
        {"blocks": [{"kind": "equation", "latex": "x^2"}]},
        registry.resolve("mathematics", "step_by_step"),
    )
    assert result["ok"] is True, result
    assert len(events) == 1


async def test_board_enforcement_keeps_unrelated_valid_operations(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    result, events = await _run_board_op(
        lesson["id"], "write_to_board",
        {"blocks": [{"kind": "paragraph", "text": "Timeline: 1914"}]},
        registry.resolve("history", "chronological"),
    )
    assert result["ok"] is True, result
    assert len(events) == 1


async def test_board_enforcement_requires_biology_diagram_labels(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    result, events = await _run_board_op(
        lesson["id"], "draw_on_board",
        {"description": "A labelled animal cell with all organelles."},
        registry.resolve("biology", "diagram_learning"),
    )
    assert result["ok"] is False
    assert result["error"] == "methodology_restriction"
    assert "labelled" in result["message"].lower()
    assert events == []


async def test_legacy_profile_does_not_restrict(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    result, events = await _run_board_op(
        lesson["id"], "write_to_board",
        {"blocks": [{"kind": "equation", "latex": "a+b"}]},
        registry.LEGACY_PROFILE,
    )
    assert result["ok"] is True, result
    assert len(events) == 1


def test_teaching_board_is_append_only_so_derivations_are_preserved() -> None:
    """Grok cannot replace an unfinished derivation: no mutation tools exist."""
    from app.board.tools import tool_schemas

    names = {schema["name"] for schema in tool_schemas()}
    assert names == {"write_to_board", "draw_on_board"}
    forbidden_fragments = ("update", "erase", "move", "clear", "delete")
    for name in names:
        assert not any(fragment in name for fragment in forbidden_fragments), name
