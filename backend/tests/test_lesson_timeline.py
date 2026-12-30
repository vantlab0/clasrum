from app.graph.planner import generate_plan
from app.voice.lesson import build_lesson_timeline
from app.voice.prompts import build_tutor_instructions


def test_timeline_uses_estimated_minutes_and_budget():
    plan = generate_plan(
        topic="Adding fractions",
        subject="Mathematics",
        learning_level="beginner",
        duration_minutes=10,
        student_memory=None,
    )
    detail = {
        "topic": "Adding fractions",
        "duration_minutes": 10,
        "plan": plan,
        "teaching_state": {
            "current_concept_id": plan["concepts"][0]["id"],
            "completed_concepts": [],
        },
    }
    timeline = build_lesson_timeline(detail)

    assert sum(item["minutes"] for item in timeline) == 10
    assert timeline[0]["label"] == "Warm-up and goal"
    assert timeline[0]["stage"] == "hook"
    assert timeline[-1]["label"] == "Wrap-up and recap"
    assert timeline[-1]["stage"] == "wrap_up"
    # Concept minutes come from planner estimated_minutes (3,3,2 for this plan).
    concept_rows = [item for item in timeline if item.get("concept_id")]
    assert [item["minutes"] for item in concept_rows] == [3, 3, 2]
    assert concept_rows[0]["status"] == "current"
    assert concept_rows[1]["status"] == "upcoming"
    assert concept_rows[0]["concept_id"] == plan["concepts"][0]["id"]
    assert "objective" in concept_rows[0]


def test_timeline_accepts_legacy_minutes_fields():
    detail = {
        "topic": "Legacy lesson",
        "duration_minutes": 9,
        "plan": {
            "concepts": [
                {"id": "a", "title": "A", "minutes": 2, "status": "completed"},
                {"id": "b", "title": "B", "duration_minutes": 3, "status": "in_progress"},
                {"id": "c", "title": "C", "minutes": 4, "status": "pending"},
            ]
        },
        "teaching_state": {"current_concept_id": "b", "completed_concepts": ["a"]},
    }
    timeline = build_lesson_timeline(detail)
    assert [(item["label"], item["minutes"], item["status"]) for item in timeline] == [
        ("A", 2, "completed"),
        ("B", 3, "current"),
        ("C", 4, "upcoming"),
    ]
    assert sum(item["minutes"] for item in timeline) == 9


def test_timeline_distributes_evenly_when_no_timing_present():
    detail = {
        "topic": "No timing",
        "duration_minutes": 10,
        "plan": {
            "concepts": [
                {"id": "a", "title": "A", "status": "completed"},
                {"id": "b", "title": "B", "status": "in_progress"},
                {"id": "c", "title": "C", "status": "pending"},
            ]
        },
        "teaching_state": {"current_concept_id": "b"},
    }
    timeline = build_lesson_timeline(detail)
    assert sum(item["minutes"] for item in timeline) == 10
    assert [item["minutes"] for item in timeline] == [4, 3, 3]
    assert [item["status"] for item in timeline] == ["completed", "current", "upcoming"]


def test_timeline_uses_timing_budget_per_concept_minutes_fallback():
    detail = {
        "topic": "Budget fallback",
        "duration_minutes": 12,
        "plan": {
            "timing_budget": {
                "total_minutes": 12,
                "warmup_minutes": 1,
                "per_concept_minutes": [4, 3, 3],
                "wrapup_minutes": 1,
            },
            "concepts": [
                {"id": "c1", "title": "One", "status": "pending"},
                {"id": "c2", "title": "Two", "status": "pending"},
                {"id": "c3", "title": "Three", "status": "pending"},
            ],
        },
        "teaching_state": {"current_concept_id": "c1"},
    }
    timeline = build_lesson_timeline(detail)
    assert sum(item["minutes"] for item in timeline) == 12
    assert [item["label"] for item in timeline] == [
        "Warm-up and goal",
        "One",
        "Two",
        "Three",
        "Wrap-up and recap",
    ]
    assert [item["minutes"] for item in timeline] == [1, 4, 3, 3, 1]


def test_prompt_renders_timeline_stages_and_time_progress():
    prompt = build_tutor_instructions(
        topic="Fractions",
        duration_minutes=10,
        timeline=[
            {
                "label": "Warm-up and goal",
                "start": "00:00",
                "end": "01:00",
                "minutes": 1,
                "status": "completed",
                "stage": "hook",
            },
            {
                "label": "Intuition behind fractions",
                "start": "01:00",
                "end": "04:00",
                "minutes": 3,
                "status": "current",
                "stage": "build/check",
                "objective": "Build intuition with a concrete picture",
            },
        ],
        elapsed_seconds=125,
        remaining_seconds=475,
    )
    assert "TIME PROGRESS: elapsed 02:05; remaining 07:55" in prompt
    assert "LESSON TIMELINE" in prompt
    assert "<hook>" in prompt
    assert "<build/check>" in prompt
    assert "goal=Build intuition with a concrete picture" in prompt
    assert "when a segment ends, move on" in prompt


def test_plan_to_dto_preserves_estimated_minutes():
    from app.contracts.mappers import plan_to_dto

    dto = plan_to_dto(
        {
            "objectives": ["o"],
            "concepts": [
                {
                    "id": "c1",
                    "title": "One",
                    "order": 1,
                    "status": "pending",
                    "objectives": ["obj"],
                    "estimated_minutes": 7,
                },
                {
                    "id": "c2",
                    "title": "Two",
                    "order": 2,
                    "status": "pending",
                    "objectives": [],
                    "minutes": 3,
                },
            ],
            "timing_budget": {"total_minutes": 10},
        }
    )
    assert dto.concepts[0].estimated_minutes == 7
    assert dto.concepts[1].estimated_minutes == 3
    dumped = dto.model_dump()
    assert dumped["concepts"][0]["estimated_minutes"] == 7
