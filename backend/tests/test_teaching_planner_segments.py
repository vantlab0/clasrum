"""Roadmap planning and segment generation normalization."""
from __future__ import annotations

import pytest

from app.teaching.contracts import LessonCursor, LessonRoadmap
from app.teaching.errors import ContractValidationError
from app.teaching.planner import LessonPlanner, RoadmapRequest
from app.teaching.providers import MockTeachingModelProvider
from app.teaching.segments import LessonSegmentGenerator, SegmentContext, normalize_segment


def _roadmap(lesson_id: str = "lesson_1", sections: int = 2) -> LessonRoadmap:
    return LessonRoadmap.model_validate(
        {
            "id": "roadmap_1",
            "lesson_id": lesson_id,
            "topic": "Newton's laws",
            "sections": [
                {"id": f"s{index + 1}", "title": f"Section {index + 1}", "objectives": ["learn"]}
                for index in range(sections)
            ],
        }
    )


def _raw_segment(**overrides):
    data = {
        "teaching_goal": "Explain inertia",
        "speech": {"text": "An object keeps doing what it was doing.", "language": "en"},
        "board_operations": [
            {
                "tool": "write",
                "operation_id": "op1",
                "content_type": "heading",
                "content": "Inertia",
                "trigger": {"type": "speech_anchor", "anchor_id": "a1"},
            },
            {
                "tool": "draw",
                "operation_id": "op2",
                "concept": "A ball continuing at constant speed",
                "drawing_instruction": "A ball with a velocity arrow.",
                "labels": ["velocity"],
            },
        ],
        "anchors": [
            {"anchor_id": "a1", "phrase": "keeps doing", "operation_ids": ["op1", "op2"]}
        ],
    }
    data.update(overrides)
    return data


# -- planner ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_planner_normalizes_backend_owned_identity():
    provider = MockTeachingModelProvider(
        [
            {
                "sections": [
                    {"id": "bad id!", "title": "Intro", "objectives": ["a", "b"]},
                    {"title": "Apply", "estimated_minutes": 7},
                ]
            }
        ]
    )
    roadmap = await LessonPlanner(provider).generate(
        RoadmapRequest(lesson_id="lesson_1", topic="Newton's laws")
    )
    assert roadmap.lesson_id == "lesson_1"
    assert roadmap.sections[0].id == "s1_intro"
    assert roadmap.sections[1].id == "s2_apply"
    assert roadmap.sections[1].estimated_minutes == 7


@pytest.mark.asyncio
async def test_planner_repairs_once_then_fails():
    provider = MockTeachingModelProvider([{"sections": []}, {"sections": [{"title": "OK"}]}])
    roadmap = await LessonPlanner(provider).generate(
        RoadmapRequest(lesson_id="lesson_1", topic="X")
    )
    assert len(roadmap.sections) == 1
    assert len(provider.requests) == 2
    assert "rejected" in provider.requests[1].user_prompt

    failing = MockTeachingModelProvider([{"sections": []}, {"sections": []}])
    with pytest.raises(ContractValidationError):
        await LessonPlanner(failing).generate(RoadmapRequest(lesson_id="lesson_1", topic="X"))


# -- segment normalization -------------------------------------------------


@pytest.mark.asyncio
async def test_spoken_answer_is_short_and_drops_unused_board_request():
    provider = MockTeachingModelProvider(
        [
            {
                "answer": "Mass measures how much inertia an object has.",
                "requires_board_action": False,
                "board_request": "ignored when false",
            }
        ]
    )
    spoken = await LessonSegmentGenerator(provider).generate_spoken_answer(
        _context(student_question="What is mass?")
    )
    assert spoken.answer.startswith("Mass measures")
    assert spoken.requires_board_action is False
    assert spoken.board_request is None
    assert provider.requests[0].purpose == "answer"
    assert provider.requests[0].max_tokens == 700


@pytest.mark.asyncio
async def test_spoken_answer_requires_board_request_when_flagged():
    provider = MockTeachingModelProvider(
        [
            {
                "answer": "Let me put Newton's second law on the board.",
                "requires_board_action": True,
                "board_request": "Write F = ma with labels.",
            }
        ]
    )
    spoken = await LessonSegmentGenerator(provider).generate_spoken_answer(
        _context(student_question="Show me the formula")
    )
    assert spoken.requires_board_action is True
    assert spoken.board_request == "Write F = ma with labels."


@pytest.mark.asyncio
async def test_spoken_answer_retries_an_empty_reply():
    provider = MockTeachingModelProvider(
        [{"answer": "  "}, {"answer": "It is the resistance to change in motion."}]
    )
    spoken = await LessonSegmentGenerator(provider).generate_spoken_answer(
        _context(student_question="What is inertia?")
    )
    assert spoken.answer.startswith("It is the resistance")
    assert len(provider.requests) == 2


def test_segment_ids_are_remapped_server_side():
    segment = normalize_segment(
        _raw_segment(),
        lesson_id="lesson_1",
        sequence=3,
        speculative=False,
        context_hash="hash",
    )
    assert segment.lesson_id == "lesson_1"
    assert segment.sequence == 3
    assert segment.id.startswith("seg_")
    op_ids = [op.operation_id for op in segment.board_operations]
    assert all(op_id.startswith("op_") for op_id in op_ids)
    assert segment.anchors[0].operation_ids == op_ids
    write = segment.board_operations[0]
    assert write.trigger.anchor_id == segment.anchors[0].anchor_id


def test_invalid_advisory_hints_are_coerced_not_fatal():
    raw = _raw_segment()
    raw["board_operations"][0]["placement"] = {"preferred_region": "middle-ish"}
    raw["board_operations"][0]["style"] = {
        "font_size": 900,
        "emphasis": "loud",
        "alignment": "diagonal",
    }
    raw["completion_policy"] = "whenever"
    segment = normalize_segment(
        raw, lesson_id="lesson_1", sequence=1, speculative=False, context_hash="h"
    )
    write = segment.board_operations[0]
    assert write.placement.preferred_region == "auto"
    assert write.style.font_size == 96
    assert write.style.emphasis == "normal"
    assert write.style.alignment == "left"
    assert segment.completion_policy == "speech_and_required_board_ops"


def test_model_cannot_park_the_lesson_with_manual_completion():
    raw = _raw_segment(completion_policy="manual")
    segment = normalize_segment(
        raw, lesson_id="lesson_1", sequence=1, speculative=False, context_hash="h"
    )
    assert segment.completion_policy == "speech_and_required_board_ops"


def test_unknown_anchor_trigger_degrades_to_immediate():
    raw = _raw_segment()
    raw["anchors"] = []
    segment = normalize_segment(
        raw, lesson_id="lesson_1", sequence=1, speculative=False, context_hash="h"
    )
    assert segment.board_operations[0].trigger.type == "immediate"


def test_duplicate_draw_concepts_are_dropped():
    raw = _raw_segment()
    raw["board_operations"].append(
        {
            "tool": "draw",
            "operation_id": "op3",
            "concept": "A ball continuing at constant speed",
            "drawing_instruction": "duplicate",
        }
    )
    raw["anchors"] = []
    segment = normalize_segment(
        raw, lesson_id="lesson_1", sequence=1, speculative=False, context_hash="h"
    )
    draws = [op for op in segment.board_operations if op.tool == "draw"]
    assert len(draws) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"tool": "board_draw_line", "operation_id": "op1"},
        {
            "tool": "draw",
            "operation_id": "op1",
            "concept": "x",
            "drawing_instruction": "y",
            "svg": "<svg/>",
        },
    ],
)
def test_invalid_operations_are_rejected_with_actionable_message(bad):
    with pytest.raises(ContractValidationError) as excinfo:
        normalize_segment(
            _raw_segment(board_operations=[bad], anchors=[]),
            lesson_id="lesson_1",
            sequence=1,
            speculative=False,
            context_hash="h",
        )
    assert "draw" in excinfo.value.message.lower() or "tool" in excinfo.value.message.lower()


# -- generator / speculation ----------------------------------------------


def _context(**overrides) -> SegmentContext:
    data = {
        "lesson_id": "lesson_1",
        "roadmap": _roadmap(),
        "cursor": LessonCursor(roadmap_section_index=0, segment_sequence=1),
        "next_sequence": 1,
        "speculative_count": 2,
    }
    data.update(overrides)
    return SegmentContext(**data)


@pytest.mark.asyncio
async def test_generator_marks_speculation_and_sequences():
    provider = MockTeachingModelProvider(
        [
            {
                "segment": _raw_segment(),
                "speculative_segments": [
                    _raw_segment(teaching_goal="Next"),
                    _raw_segment(teaching_goal="Later"),
                ],
            }
        ]
    )
    batch = await LessonSegmentGenerator(provider, speculative_segments=2).generate(_context())
    assert batch.segment.sequence == 1
    assert [s.sequence for s in batch.speculative_segments] == [2, 3]
    assert all(s.speculative for s in batch.speculative_segments)
    assert all(s.context_hash == _context().context_hash() for s in batch.speculative_segments)


@pytest.mark.asyncio
async def test_bad_speculative_segment_never_fails_current_segment():
    provider = MockTeachingModelProvider(
        [
            {
                "segment": _raw_segment(),
                "speculative_segments": [
                    {"teaching_goal": "broken", "speech": {"text": "x"}, "board_operations": [{"tool": "hack"}]},
                ],
            }
        ]
    )
    batch = await LessonSegmentGenerator(provider, speculative_segments=2).generate(_context())
    assert batch.segment.sequence == 1
    assert batch.speculative_segments == []


@pytest.mark.asyncio
async def test_generator_repairs_invalid_segment_once():
    provider = MockTeachingModelProvider(
        [{"segment": {"speech": {"text": ""}}}, {"segment": _raw_segment()}]
    )
    batch = await LessonSegmentGenerator(provider).generate(_context())
    assert batch.segment.sequence == 1
    assert len(provider.requests) == 2


def test_context_hash_changes_with_section_and_question_not_sequence():
    base = _context().context_hash()
    assert _context(cursor=LessonCursor(roadmap_section_index=1, segment_sequence=1)).context_hash() != base
    assert _context(student_question="why?").context_hash() != base
    # Sequence position is not context: advancing the cursor must not
    # invalidate speculation generated for the next segment.
    assert _context(next_sequence=2).context_hash() == base


def test_speculation_validity():
    segment = normalize_segment(
        _raw_segment(), lesson_id="lesson_1", sequence=2, speculative=True, context_hash="abc"
    )
    generator = LessonSegmentGenerator(MockTeachingModelProvider())
    assert generator.is_speculation_valid(segment, "abc")
    assert not generator.is_speculation_valid(segment, "other")
