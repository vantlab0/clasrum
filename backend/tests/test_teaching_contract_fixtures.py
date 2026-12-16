"""Checked-in teaching contract fixtures must validate against the code."""
from __future__ import annotations

import json
from pathlib import Path

from app.board.objects import BoardObject
from app.teaching.contracts import DrawingRequest, LessonSegment, WriteOperation
from app.teaching.events import TEACHING_EVENT_TYPES

CONTRACTS = Path(__file__).resolve().parents[2] / "docs" / "contracts"


def _load(name: str) -> dict:
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def test_lesson_segment_fixture_validates():
    segment = LessonSegment.model_validate(_load("lesson_segment.example.json"))
    assert [op.tool for op in segment.board_operations] == ["write", "draw"]


def test_drawing_request_fixture_validates():
    request = DrawingRequest.model_validate(_load("drawing_request.example.json"))
    assert request.output_format == "svg"
    assert request.visual_style == "educational_freehand"


def test_write_request_fixture_validates():
    operation = WriteOperation.model_validate(_load("write_request.example.json"))
    assert operation.format == "latex"
    assert operation.content == "F = ma"


def test_board_object_fixture_validates():
    obj = BoardObject.model_validate(_load("board_object.example.json"))
    assert obj.owner == "ai"
    assert obj.content.kind == "svg_illustration"
    assert obj.bounds.x + obj.bounds.w <= 1.0


def test_teaching_event_envelope_fixture_is_well_formed():
    event = _load("teaching_event.example.json")
    assert set(event) == {
        "event_id",
        "schema_version",
        "event_type",
        "lesson_id",
        "segment_id",
        "operation_id",
        "sequence",
        "timestamp",
        "payload",
    }
    assert event["event_type"] in TEACHING_EVENT_TYPES
    assert event["schema_version"] == "1.0"


def test_teaching_event_type_fixture_matches_code():
    fixture = set(_load("teaching_event_types.json")["event_types"])
    assert fixture == set(TEACHING_EVENT_TYPES)
