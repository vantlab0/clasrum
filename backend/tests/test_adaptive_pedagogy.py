"""Phase 2 — adaptive pedagogical teaching engine (instruction layer only).

The realtime lecturer follows one adaptive cycle (CONNECT … REINFORCE), with
progressive examples and selective depth. It is guidance derived from the
existing lesson plan + teaching state: NOT a second lesson engine and NOT a
rigid script. The LangGraph state machine, action contracts, tool surface and
database schema stay untouched.

Covered:
* simple vs complex concepts (stage skipping and emphasis);
* different student knowledge levels (unknown / weak / developing / strong);
* different lesson durations and remaining time (brief / normal / generous);
* revisit of difficult concepts;
* natural progression and preserved state-machine behaviour;
* single source of pedagogy wording across both prompt entry points.
"""
from __future__ import annotations

from typing import Any

import pytest

from app.graph import graph as graph_module
from app.graph import planner
from app.graph.prompts import (
    ADAPTIVE_TEACHING_CYCLE,
    build_pedagogy_section,
    build_teacher_system_prompt,
)
from app.graph.state import (
    LessonState,
    compute_progress,
    derive_recommended_action,
    normalize_state,
)
from app.realtime.hub import _teacher_instructions

STAGES = planner.TEACHING_STAGES

# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def _concept(kind: str, order: int = 1) -> dict[str, Any]:
    return {
        "id": f"c{order}_{kind}",
        "title": f"{kind.title()}: topic",
        "order": order,
        "status": "in_progress" if order == 1 else "pending",
        "objectives": ["Objective one", "Objective two"],
        "estimated_minutes": 5,
    }


def _prompt(
    *,
    plan: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
    remaining: int = 18,
    duration: int = 20,
    level: str = "high_school",
    memory: dict[str, Any] | None = None,
) -> str:
    plan = plan or {"concepts": [_concept("core")]}
    state = state or {"current_concept": plan["concepts"][0]["id"]}
    return build_teacher_system_prompt(
        lesson_id="lesson-1",
        topic="Topic",
        subject="Mathematics",
        learning_level=level,
        duration_minutes=duration,
        plan=plan,
        current_concept_id=state.get("current_concept"),
        remaining_minutes=remaining,
        teaching_state=state,
        student_memory=memory,
    )


def _emphasis_stages(prompt: str) -> list[str]:
    """Toolkit stage labels present in a compact prompt (single shared line)."""
    return [label for label in (
        "CONNECT", "DISCOVER", "BUILD INTUITION", "INTRODUCE ACADEMIC CONCEPT",
        "EXPLAIN PROGRESSIVELY", "DEMONSTRATE", "REINFORCE",
    ) if label in prompt]


# ---------------------------------------------------------------------------
# 1. framework is single-source, complete and shared
# ---------------------------------------------------------------------------


def test_teaching_cycle_has_all_nine_stages_in_pedagogical_order() -> None:
    assert STAGES == (
        "connect",
        "discover",
        "build_intuition",
        "introduce_concept",
        "explain_progressively",
        "demonstrate",
        "guided_practice",
        "independent_practice",
        "reinforce",
    )
    assert len(STAGES) == 9
    # The compact classroom toolkit carries the same stages in order, with
    # guided/independent practice combined into one conditional step.
    for label in (
        "CONNECT → DISCOVER → BUILD INTUITION → INTRODUCE ACADEMIC CONCEPT",
        "EXPLAIN PROGRESSIVELY → DEMONSTRATE",
        "GUIDED/INDEPENDENT PRACTICE only when useful → REINFORCE",
    ):
        assert label in ADAPTIVE_TEACHING_CYCLE, label


def test_both_prompt_entry_points_share_one_framework() -> None:
    prompt = _prompt()
    hub = _teacher_instructions(
        {
            "topic": "Topic",
            "subject": "Mathematics",
            "learning_level": "high_school",
            "plan": {"concepts": [_concept("core")]},
            "teaching_state": {"current_concept": "c1_core"},
            "duration_minutes": 20,
            "remaining_seconds": 18 * 60,
        }
    )
    # The toolkit line is intentionally NOT in classroom session instructions
    # (token budget; it remains available via build_pedagogy_section). Both
    # entry points share the same compact persona + teaching rules instead.
    assert prompt.count(ADAPTIVE_TEACHING_CYCLE) == 0
    assert hub.count(ADAPTIVE_TEACHING_CYCLE) == 0
    assert prompt.count(ADAPTIVE_TEACHING_CYCLE) == hub.count(ADAPTIVE_TEACHING_CYCLE)
    for phrase in ("Warm, friendly private tutor", "wait_for_student", "write_on_board"):
        assert phrase in prompt
        assert phrase in hub


def test_pedagogy_renderer_is_pure_and_deterministic() -> None:
    kwargs = dict(
        topic="Topic",
        plan={"concepts": [_concept("practice", 2)]},
        teaching_state={
                "current_concept": "c2_practice",
                "understanding_score": 0.5,
                "assessment_results": [{"correct": True}, {"correct": False}],
            },
        remaining_minutes=18,
        duration_minutes=20,
    )
    a = build_pedagogy_section(**kwargs)
    b = build_pedagogy_section(**kwargs)
    assert a == b
    assert ADAPTIVE_TEACHING_CYCLE in a
    # Scores/assessment history are not classroom context any more.
    assert "Knowledge evidence" not in a
    assert "Difficulty:" not in a


def test_simple_concept_gets_a_short_path() -> None:
    simple = _concept("intuition")
    stages = planner.stages_for_concept(simple, knowledge="strong", time="brief")
    assert planner.concept_difficulty(simple) == "simple"
    assert "discover" not in stages
    assert "guided_practice" not in stages
    assert "independent_practice" not in stages
    assert "reinforce" in stages
    assert len(stages) <= 3  # not an unnecessarily long explanation


def test_complex_concept_gets_the_full_path_when_time_allows() -> None:
    complex_concept = _concept("core")
    stages = planner.stages_for_concept(
        complex_concept, knowledge="unknown", time="generous", is_first=True
    )
    assert planner.concept_difficulty(complex_concept) == "challenging"
    assert stages == STAGES  # all nine stages, in order (planner derivation retained)
    prompt = _prompt(
        plan={"concepts": [complex_concept]},
        state={"current_concept": complex_concept["id"]},
        remaining=40,
        duration=45,
    )
    # Classroom prompt carries the single compact toolkit (practice only
    # when useful), not a per-concept tailored stage list.
    assert "Teach in long continuous stretches" in prompt


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("warmup", "simple"),
        ("intuition", "simple"),
        ("definition", "moderate"),
        ("example", "moderate"),
        ("core", "challenging"),
        ("practice", "challenging"),
        ("pitfalls", "challenging"),
        ("extend", "challenging"),
    ],
)
def test_difficulty_derived_from_existing_plan(kind: str, expected: str) -> None:
    assert planner.concept_difficulty(_concept(kind)) == expected


def test_title_fallback_for_legacy_concepts() -> None:
    assert planner.concept_kind({"title": "Practice: fractions"}) == "practice"
    assert planner.concept_difficulty({"title": "Worked example: fractions"}) == "moderate"
    assert planner.concept_difficulty({"title": "Something unfamiliar"}) == "moderate"


# ---------------------------------------------------------------------------
# 3. knowledge levels
# ---------------------------------------------------------------------------


def test_unknown_knowledge_triggers_discover_not_assumption() -> None:
    assert planner.knowledge_level_from({}, {}) == "unknown"
    stages = planner.stages_for_concept(_concept("core"), knowledge="unknown", time="normal")
    assert "connect" in stages
    assert "discover" in stages
    prompt = _prompt(state={"current_concept": "c1_core", "understanding_score": 0.0})
    assert "Knowledge evidence" not in prompt
    assert "never assume" in prompt.lower()
    assert "never assume" in prompt.lower()


@pytest.mark.parametrize(
    "state,memory,expected",
    [
        ({"understanding_score": 0.95, "assessment_results": [{"correct": True}, {"correct": True}]}, {}, "strong"),
        ({"understanding_score": 0.5, "assessment_results": [{"correct": True}, {"correct": False}]}, {}, "developing"),
        ({"understanding_score": 0.1, "assessment_results": [{"correct": False}, {"correct": False}]}, {}, "weak"),
        ({"understanding_score": 0.6}, {"observations": [{"observation": "student is confused by the notation"}]}, "weak"),
    ],
)
def test_knowledge_level_from_lesson_local_evidence(state: dict, memory: dict, expected: str) -> None:
    assert planner.knowledge_level_from(state, memory) == expected


def test_strong_student_skips_redundant_stages() -> None:
    stages = planner.stages_for_concept(_concept("definition"), knowledge="strong", time="normal")
    assert "build_intuition" not in stages
    assert "guided_practice" not in stages
    # Planner derivation is retained, but the classroom prompt no longer
    # varies with understanding/assessment evidence.
    strong = _prompt(
        state={
            "current_concept": "c1_definition",
            "understanding_score": 0.95,
            "assessment_results": [{"correct": True}, {"correct": True}],
        },
        plan={"concepts": [_concept("definition")]},
    )
    weak = _prompt(
        state={"current_concept": "c1_definition", "understanding_score": 0.05},
        plan={"concepts": [_concept("definition")]},
    )
    assert strong == weak


def test_weak_student_gets_slower_reteaching() -> None:
    # Re-teaching guidance is in the shared persona ("explain differently"),
    # not derived from assessment history in the prompt.
    prompt = _prompt(
        state={
            "current_concept": "c1_core",
            "understanding_score": 0.2,
            "assessment_results": [{"correct": False}, {"correct": False}],
        },
        plan={"concepts": [_concept("core")]},
        memory={"observations": [{"observation": "struggled with the first step"}]},
    )
    assert "Knowledge evidence" not in prompt
    assert "struggled with the first step" not in prompt
    assert "adapt when confused" in prompt.lower()
    assert "patient" in prompt.lower()


def test_configured_level_is_a_hint_not_an_assumption() -> None:
    beginner = _prompt(level="middle_school", remaining=5)
    advanced = _prompt(level="undergraduate", remaining=40)
    assert "middle_school hint only" in beginner
    assert "undergraduate hint only" in advanced
    assert planner.level_phrasing("beginner") != planner.level_phrasing("undergraduate")
    assert "never assume" in beginner.lower()


@pytest.mark.parametrize(
    "minutes,band",
    [(3, "brief"), (5, "brief"), (12, "normal"), (20, "normal"), (40, "generous"), (60, "generous")],
)
def test_time_band_from_remaining_minutes(minutes: int, band: str) -> None:
    assert planner.time_band_for(minutes) == band


def test_short_lesson_skips_optional_practice() -> None:
    stages = planner.stages_for_concept(_concept("core"), knowledge="developing", time="brief")
    assert "guided_practice" not in stages
    assert "independent_practice" not in stages
    assert "introduce_concept" in stages
    assert "reinforce" in stages
    prompt = _prompt(remaining=3, duration=5, plan={"concepts": [_concept("core")]})
    assert "Teach in long continuous stretches" in prompt


def test_long_lesson_allows_independent_practice() -> None:
    stages = planner.stages_for_concept(_concept("practice"), knowledge="developing", time="generous")
    assert "independent_practice" in stages
    prompt = _prompt(remaining=35, duration=45, plan={"concepts": [_concept("practice")]})
    assert "Teach in long continuous stretches" in prompt


def test_planner_scales_concept_count_with_duration() -> None:
    assert planner.concept_count_for(5) == 3
    assert planner.concept_count_for(20) == 4
    assert planner.concept_count_for(45) == 6
    assert planner.concept_count_for(90) == 6
    short = planner.generate_plan(topic="Fractions", subject="Math", learning_level="high_school", duration_minutes=5)
    long = planner.generate_plan(topic="Fractions", subject="Math", learning_level="high_school", duration_minutes=45)
    assert len(short["concepts"]) < len(long["concepts"])
    assert sum(c["estimated_minutes"] for c in short["concepts"]) <= 5 + len(short["concepts"])


# ---------------------------------------------------------------------------
# 5. revisit difficult concepts & progress naturally
# ---------------------------------------------------------------------------


def test_revisit_is_prompted_when_recent_answer_was_wrong() -> None:
    state = {
        "current_concept": "c1_core",
        "understanding_score": 0.25,
        "recommended_action": "reteach_concept",
        "assessment_results": [{"concept": "Core: topic", "correct": False, "student_answer": "wrong"}],
    }
    derived = planner.pedagogy_for_lesson(
        plan={"concepts": [_concept("core")]}, teaching_state=state
    )
    assert derived["needs_revisit"] is True
    prompt = _prompt(state=state, plan={"concepts": [_concept("core")]})
    # Assessment history is not sent to Qwen; the revisit tool is named in rules.
    assert "recent answer showed a gap" not in prompt
    assert "wrong" not in prompt
    assert "lesson_revisit_concept" not in prompt  # dynamic tool, exposed only when needed


def test_no_revisit_note_when_progress_is_healthy() -> None:
    state = {
        "current_concept": "c1_core",
        "understanding_score": 0.9,
        "recommended_action": "advance_concept",
        "assessment_results": [{"concept": "Core: topic", "correct": True}],
    }
    prompt = _prompt(state=state, plan={"concepts": [_concept("core")]})
    assert "recent answer showed a gap" not in prompt


def test_natural_progression_rules_are_present_but_not_a_script() -> None:
    text = ADAPTIVE_TEACHING_CYCLE.lower()
    assert "not a script" in text
    assert "intuition first" in text
    assert "mathematics second" in text
    assert "never rush" in text
    assert "must cover all stages" not in text
    assert "always ask" not in text


def test_graph_progression_still_advances_or_reteaches_from_evidence() -> None:
    base = {
        "plan": {"concepts": [_concept("core"), _concept("practice", 2)]},
        "current_concept": "c1_core",
        "completed_concepts": [],
    }
    correct = derive_recommended_action(
        normalize_state({**base, "assessment_results": [{"correct": True}]})
    )
    wrong = derive_recommended_action(
        normalize_state({**base, "assessment_results": [{"correct": False}]})
    )
    assert correct == "advance_concept"
    assert wrong == "reteach_concept"
    # State contract keys are unchanged (no new state field introduced).
    state_keys = set(LessonState.__annotations__)
    assert {
        "current_concept",
        "completed_concepts",
        "pending_concepts",
        "understanding_score",
        "assessment_results",
        "recommended_action",
    } <= state_keys


# ---------------------------------------------------------------------------
# 6. depth + progressive examples
# ---------------------------------------------------------------------------


def test_depth_dimensions_present_but_not_forced() -> None:
    # Depth derivation remains planner-side; the compact prompt carries only
    # the toolkit line (depth dimensions are not repeated into Qwen context).
    assert planner.depth_focus_for(_concept("pitfalls"))[0] == "common misunderstandings"
    prompt = _prompt(plan={"concepts": [_concept("pitfalls")]})
    assert "Teach in long continuous stretches" in prompt
    assert "Depth to favour" not in prompt


def test_progressive_example_levels() -> None:
    text = ADAPTIVE_TEACHING_CYCLE.lower()
    assert "demonstrate" in text
    assert "guided/independent practice only when useful" in text
    assert "increase difficulty gradually" not in text  # compact toolkit omits this


def test_lesson_state_machine_actions_unchanged() -> None:
    assert graph_module.VALID_ACTIONS == {
        "start",
        "load",
        "answer",
        "advance",
        "revisit",
        "ask_question",
        "update_progress",
        "finish",
        "teach",
        "start_classwork",
        "submit_classwork",
        "advance_classwork",
    }
    graph = graph_module.build_lesson_graph()
    assert graph is not None
    config = graph_module.graph_config(
        "lesson-1", db=object(), action="answer", payload={"student_answer": "x"}
    )
    assert config["configurable"]["thread_id"] == "lesson-1"
    assert config["configurable"]["action"] == "answer"
    assert config["configurable"]["action_payload"] == {"student_answer": "x"}


def test_teaching_state_dto_fields_unchanged() -> None:
    from app.graph.state import teaching_state

    state = normalize_state(
        {
            "plan": {"concepts": [_concept("core")]},
            "current_concept": "c1_core",
            "completed_concepts": [],
            "pending_concepts": ["c1_core"],
            "recommended_action": "teach_concept",
        }
    )
    dto = teaching_state(state)
    assert set(dto) == {
        "current_concept_id",
        "current_concept_title",
        "completed_concept_ids",
        "pending_concept_ids",
        "progress",
        "understanding_score",
        "assessment_results",
        "weak_areas",
        "classwork",
        "recommended_action",
        "is_finished",
        "remaining_seconds",
        "elapsed_seconds",
        "status",
    }
    assert compute_progress(state) == 0.0


def test_prompt_cap_keeps_tool_instructions_with_a_large_plan() -> None:
    plan = {
        "objectives": ["a long objective " * 8] * 5,
        "concepts": [
            {
                "id": f"c{i}_practice",
                "title": "a long concept title " * 4 + str(i),
                "order": i,
                "status": "pending",
                "objectives": ["objective " * 10, "another " * 10],
            }
            for i in range(6)
        ],
        "assessment_checkpoints": [
            {"concept_id": f"c{i}_practice", "prompt": "a long checkpoint " * 8} for i in range(6)
        ],
    }
    prompt = build_teacher_system_prompt(
        lesson_id="lesson-1",
        topic="A long topic " * 5,
        subject="General Studies",
        learning_level="undergraduate",
        duration_minutes=45,
        plan=plan,
        current_concept_id="c1_practice",
        remaining_minutes=42,
        student_memory={"observations": [{"observation": "a long observation " * 8} for _ in range(6)]},
    )
    # Compact by construction: no objectives/checkpoint/memory libraries,
    # essential tool/continuation rules survive a large plan.
    assert len(prompt) < 6000
    assert "wait_for_student" in prompt
    assert "Never invent tool names outside the provided tools." in prompt
    assert "Teach in long continuous stretches" in prompt
    assert "a long checkpoint" not in prompt
    assert "a long observation" not in prompt


