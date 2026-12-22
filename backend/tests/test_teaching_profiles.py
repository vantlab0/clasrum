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
