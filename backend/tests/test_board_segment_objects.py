"""Unified board objects + structured WRITE service on the real board engine."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.board.objects import (
    BoardManagementOperation,
    BoardObject,
    SvgIllustrationContent,
)
from app.board.service import BoardService
from app.db.constants import BoardEventSource
from app.db.session import session_scope
from app.teaching.contracts import DrawOperation, DrawingResult, WriteOperation
from app.teaching.errors import WriteValidationError
from app.teaching.writing import BlackboardWriteService

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="10" y="10" width="200" height="100" fill="#2979FF"/>'
    "</svg>"
)


def _write(**overrides) -> WriteOperation:
    data = {
        "tool": "write",
        "operation_id": "op_write_1",
        "content_type": "heading",
        "content": "Newton's Second Law",
    }
    data.update(overrides)
    return WriteOperation.model_validate(data)


def _draw() -> DrawOperation:
    return DrawOperation.model_validate(
        {
            "tool": "draw",
            "operation_id": "op_draw_1",
            "concept": "A box pushed horizontally",
            "drawing_instruction": "A box with a force arrow.",
            "labels": ["Applied force"],
        }
    )


def _drawing_result() -> DrawingResult:
    return DrawingResult(
        drawing_id="op_draw_1",
        svg_content=VALID_SVG,
        view_box="0 0 800 500",
        element_count=2,
        content_hash="a" * 64,
    )


@pytest.mark.asyncio
async def test_write_service_places_and_persists_structured_content(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    async with session_scope() as db:
        heading = await writer.execute(
            db, lesson["id"], _write(), segment_id="seg_1"
        )
        equation = await writer.execute(
            db,
            lesson["id"],
            _write(
                operation_id="op_write_2",
                content_type="equation",
                content="F = ma",
                format="latex",
            ),
            segment_id="seg_1",
        )
        document = await board.reconstruct_document(db, lesson["id"])

    assert heading.type == "write_heading"
    assert equation.type == "write_equation"
    assert heading.payload["operation_id"] == "op_write_1"
    assert heading.payload["segment_id"] == "seg_1"
    assert heading.payload["page_id"] == "page_0"
    assert len(document["elements"]) == 2
    assert document["elements"][1]["payload"]["latex"] == "F = ma"


@pytest.mark.asyncio
async def test_svg_illustration_is_one_independent_board_object(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    async with session_scope() as db:
        record = await writer.append_svg_illustration(
            db,
            lesson["id"],
            _drawing_result(),
            _draw(),
            segment_id="seg_1",
            region={"x": 0.5, "y": 0.5, "w": 0.4, "h": 0.3},
        )
        document = await board.reconstruct_document(db, lesson["id"])
    assert record.type == "svg_illustration"
    element = document["elements"][0]
    assert element["payload"]["svg"].startswith("<svg")
    assert element["payload"]["operation_id"] == "op_draw_1"
    assert element["payload"]["region"] == {"x": 0.5, "y": 0.5, "w": 0.4, "h": 0.3}


@pytest.mark.asyncio
async def test_ai_management_erases_ai_objects_but_never_student_ink(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    async with session_scope() as db:
        ai_record = await writer.execute(
            db, lesson["id"], _write(), segment_id="seg_1"
        )
        student_record = await board.append_event(
            db,
            lesson["id"],
            "write_text",
            {"text": "student note", "style": "body", "position": {"x": 0.1, "y": 0.8}},
            source=BoardEventSource.STUDENT,
        )
        erased = await writer.erase_ai_object(db, lesson["id"], ai_record.element_id)
        assert erased.type == "erase_element"
        with pytest.raises(WriteValidationError, match="student"):
            await writer.erase_ai_object(db, lesson["id"], student_record.element_id)


@pytest.mark.asyncio
async def test_duplicate_svg_request_does_not_duplicate_board_object(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    operation = _draw()
    result = _drawing_result()
    async with session_scope() as db:
        first = await writer.append_svg_illustration(
            db, lesson["id"], result, operation, segment_id="seg_1",
            region={"x": 0.5, "y": 0.5, "w": 0.4, "h": 0.3},
        )
        second = await writer.append_svg_illustration(
            db, lesson["id"], result, operation, segment_id="seg_1",
            region={"x": 0.5, "y": 0.5, "w": 0.4, "h": 0.3},
        )
        document = await board.reconstruct_document(db, lesson["id"])
    assert first.event_id == second.event_id
    assert len(document["elements"]) == 1


@pytest.mark.asyncio
async def test_structured_table_write_is_one_native_board_event(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    operation = WriteOperation.model_validate(
        {
            "tool": "write",
            "operation_id": "op_table",
            "content_type": "table",
            "format": "table",
            "table": {
                "columns": [{"key": "q", "width_flex": 1.4}, {"key": "v"}],
                "rows": [
                    {"cells": [{"text": "Mass", "header": True}, {"text": "Value", "header": True}]},
                    {"cells": [{"text": "acceleration"}, {"latex": "a"}]},
                ],
                "header": True,
                "caption": "Measurements",
            },
        }
    )
    async with session_scope() as db:
        record = await writer.execute(db, lesson["id"], operation, segment_id="seg_1")
        document = await board.reconstruct_document(db, lesson["id"])
    assert record.type == "write_table"
    element = document["elements"][0]
    assert element["level"] == 2
    assert element["payload"]["row_count"] == 2
    assert element["payload"]["column_count"] == 2
    assert element["payload"]["caption"] == "Measurements"
    assert element["payload"]["rows"][1]["cells"][1]["latex"] == "a"
    assert element["position"] and element["size"]


@pytest.mark.asyncio
async def test_visibility_and_reorder_persist_through_snapshots(
    client, seeded_student, make_lesson
):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    writer = BlackboardWriteService(board)
    async with session_scope() as db:
        ai_record = await writer.execute(
            db, lesson["id"], _write(), segment_id="seg_1"
        )
        student_record = await board.append_event(
            db,
            lesson["id"],
            "write_text",
            {"text": "student ink", "style": "body"},
            source=BoardEventSource.STUDENT,
        )
        hidden = await writer.set_visibility(
            db, lesson["id"], ai_record.element_id, visible=False
        )
        reordered = await writer.reorder_object(
            db, lesson["id"], ai_record.element_id, z_index=7
        )
        assert hidden.type == "set_visibility"
        assert reordered.type == "reorder_element"
        with pytest.raises(WriteValidationError, match="student"):
            await writer.set_visibility(
                db, lesson["id"], student_record.element_id, visible=False
            )
        with pytest.raises(WriteValidationError, match="student"):
            await writer.reorder_object(
                db, lesson["id"], student_record.element_id, z_index=1
            )
        await board.create_snapshot(db, lesson["id"], force=True)
        document = await board.reconstruct_document(db, lesson["id"])
    element = next(
        item for item in document["elements"] if item["element_id"] == ai_record.element_id
    )
    assert element["visibility"] == "hidden"
    assert element["z_index"] == 7


def test_layout_config_keeps_avatar_exclusion():
    from app.board.layout import (
        BlackboardLayoutManager,
        LayoutConfig,
        Rect,
        current_exclusion_rect,
    )

    token = current_exclusion_rect.set((0.0, 0.6, 0.3, 0.4))
    try:
        manager = BlackboardLayoutManager(
            {"elements": []}, config=LayoutConfig(max_content_width=0.56)
        )
    finally:
        current_exclusion_rect.reset(token)
    assert manager.config.max_content_width == pytest.approx(0.56)
    assert manager.config.exclusion_rect == Rect(0.0, 0.6, 0.3, 0.4)


def test_board_object_contract_rejects_type_content_mismatch():
    with pytest.raises(ValidationError):
        BoardObject.model_validate(
            {
                "id": "obj_1",
                "page_id": "page_0",
                "type": "equation",
                "owner": "ai",
                "source_event_id": "evt_1",
                "bounds": {"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.2},
                "content": SvgIllustrationContent(
                    svg_content=VALID_SVG, content_hash="a" * 64
                ).model_dump(),
            }
        )


def test_board_object_contract_rejects_ai_annotation():
    with pytest.raises(ValidationError):
        BoardObject.model_validate(
            {
                "id": "obj_1",
                "page_id": "page_0",
                "type": "annotation",
                "owner": "ai",
                "source_event_id": "evt_1",
                "bounds": {"x": 0.1, "y": 0.1, "w": 0.4, "h": 0.2},
                "content": {
                    "kind": "annotation",
                    "points": [[0.1, 0.1], [0.2, 0.2]],
                },
            }
        )


def test_board_object_bounds_must_fit_board():
    with pytest.raises(ValidationError):
        BoardObject.model_validate(
            {
                "id": "obj_1",
                "page_id": "page_0",
                "type": "text",
                "owner": "ai",
                "source_event_id": "evt_1",
                "bounds": {"x": 0.8, "y": 0.1, "w": 0.4, "h": 0.2},
                "content": {"kind": "text", "text": "hello"},
            }
        )


def test_management_erase_requires_scope():
    with pytest.raises(ValidationError):
        BoardManagementOperation.model_validate(
            {"operation": "erase_object", "lesson_id": "lesson_1"}
        )
