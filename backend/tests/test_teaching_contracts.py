"""Strict teaching contracts: two tools only, no SVG in DRAW, bounded content."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.teaching.contracts import (
    MAX_OPERATIONS_PER_SEGMENT,
    LessonRoadmap,
    LessonSegment,
    WriteOperation,
)


def _segment(**overrides):
    data = {
        "id": "seg_1",
        "lesson_id": "lesson_1",
        "sequence": 1,
        "teaching_goal": "Introduce Newton's second law",
        "speech": {"text": "Imagine pushing a box across the floor.", "language": "en"},
        "board_operations": [
            {
                "tool": "write",
                "operation_id": "op_write_1",
                "content_type": "heading",
                "content": "Newton's Second Law",
            },
            {
                "tool": "draw",
                "operation_id": "op_draw_1",
                "concept": "A box being pushed horizontally",
                "drawing_instruction": "A box with a force arrow and labels.",
                "labels": ["Applied force", "Mass"],
            },
        ],
        "anchors": [
            {
                "anchor_id": "anc_1",
                "phrase": "Imagine pushing a box",
                "operation_ids": ["op_write_1", "op_draw_1"],
            }
        ],
        "completion_policy": "speech_and_required_board_ops",
    }
    data.update(overrides)
    return data


def test_valid_segment_roundtrip():
    segment = LessonSegment.model_validate(_segment())
    assert [op.tool for op in segment.board_operations] == ["write", "draw"]
    assert segment.anchors[0].operation_ids == ["op_write_1", "op_draw_1"]


def test_third_teaching_tool_is_rejected():
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                board_operations=[
                    {
                        "tool": "draw_line",
                        "operation_id": "op_1",
                        "start": {"x": 0.1, "y": 0.1},
                        "end": {"x": 0.2, "y": 0.2},
                    }
                ]
            )
        )


def test_draw_cannot_carry_svg_or_primitive_geometry():
    for forbidden in (
        {"svg": "<svg></svg>"},
        {"svg_content": "<svg></svg>"},
        {"points": [{"x": 0.1, "y": 0.2}]},
        {"commands": ["M 0 0 L 1 1"]},
    ):
        operation = {
            "tool": "draw",
            "operation_id": "op_draw",
            "concept": "cell",
            "drawing_instruction": "draw a cell",
            **forbidden,
        }
        with pytest.raises(ValidationError):
            LessonSegment.model_validate(
                _segment(board_operations=[operation], anchors=[])
            )


def test_anchor_must_reference_existing_operations():
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                anchors=[
                    {
                        "anchor_id": "anc_1",
                        "phrase": "hello",
                        "operation_ids": ["op_does_not_exist"],
                    }
                ]
            )
        )


def test_speech_anchor_trigger_must_reference_known_anchor():
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                board_operations=[
                    {
                        "tool": "write",
                        "operation_id": "op_1",
                        "content_type": "equation",
                        "content": "F = ma",
                        "format": "latex",
                        "trigger": {"type": "speech_anchor", "anchor_id": "anc_missing"},
                    }
                ],
                anchors=[],
            )
        )


def test_operation_cap():
    operations = [
        {
            "tool": "write",
            "operation_id": f"op_{index}",
            "content_type": "note",
            "content": f"line {index}",
        }
        for index in range(MAX_OPERATIONS_PER_SEGMENT + 1)
    ]
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(_segment(board_operations=operations, anchors=[]))


def test_latex_bounds_and_markup_rejection():
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                board_operations=[
                    {
                        "tool": "write",
                        "operation_id": "op_1",
                        "content_type": "equation",
                        "content": "x" * 2000,
                        "format": "latex",
                    }
                ],
                anchors=[],
            )
        )
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                board_operations=[
                    {
                        "tool": "write",
                        "operation_id": "op_1",
                        "content_type": "equation",
                        "content": "<script>x</script>",
                        "format": "latex",
                    }
                ],
                anchors=[],
            )
        )


def test_no_arbitrary_code_fields():
    with pytest.raises(ValidationError):
        LessonSegment.model_validate(
            _segment(
                board_operations=[
                    {
                        "tool": "write",
                        "operation_id": "op_1",
                        "content_type": "note",
                        "content": "hello",
                        "code": "os.system('rm -rf /')",
                    }
                ],
                anchors=[],
            )
        )


def test_structured_table_contract():
    from app.teaching.contracts import TableData

    table = TableData.model_validate(
        {
            "columns": [{"key": "q"}, {"key": "v"}],
            "rows": [
                {"cells": [{"text": "Mass", "header": True}, {"text": "Value", "header": True}]},
                {"cells": [{"text": "acceleration"}, {"latex": r"a = \frac{F}{m}"}]},
            ],
            "header": True,
            "caption": "Newton's second law",
        }
    )
    operation = WriteOperation.model_validate(
        {
            "tool": "write",
            "operation_id": "op_table",
            "content_type": "table",
            "table": table.model_dump(),
            "format": "table",
        }
    )
    assert operation.table is not None
    assert operation.table.rows[1].cells[1].latex


def test_legacy_table_text_remains_valid():
    operation = WriteOperation.model_validate(
        {
            "tool": "write",
            "operation_id": "op_table",
            "content_type": "table",
            "content": "Quantity | Value\nMass | 2 kg",
            "format": "table",
        }
    )
    assert operation.table is None


@pytest.mark.parametrize(
    "table",
    [
        {  # row spans more columns than exist
            "columns": [{"key": "a"}],
            "rows": [{"cells": [{"text": "x", "colspan": 3}]}],
        },
        {  # empty cell
            "columns": [{"key": "a"}],
            "rows": [{"cells": [{"text": "  "}]}],
        },
        {  # latex markup injection
            "columns": [{"key": "a"}],
            "rows": [{"cells": [{"latex": "<script>x</script>"}]}],
        },
        {  # duplicate column keys
            "columns": [{"key": "a"}, {"key": "a"}],
            "rows": [{"cells": [{"text": "x"}]}],
        },
    ],
)
def test_invalid_structured_tables_are_rejected(table):
    from app.teaching.contracts import TableData

    with pytest.raises(ValidationError):
        TableData.model_validate(table)


def test_structured_table_requires_table_content_type():
    from app.teaching.contracts import TableData

    table = TableData.model_validate(
        {"columns": [{"key": "a"}], "rows": [{"cells": [{"text": "x"}]}]}
    )
    with pytest.raises(ValidationError):
        WriteOperation.model_validate(
            {
                "tool": "write",
                "operation_id": "op_1",
                "content_type": "heading",
                "content": "not a table",
                "table": table.model_dump(),
            }
        )


def test_roadmap_requires_unique_section_ids():
    with pytest.raises(ValidationError):
        LessonRoadmap.model_validate(
            {
                "id": "roadmap_1",
                "lesson_id": "lesson_1",
                "topic": "Physics",
                "sections": [
                    {"id": "s1", "title": "One"},
                    {"id": "s1", "title": "Two"},
                ],
            }
        )
