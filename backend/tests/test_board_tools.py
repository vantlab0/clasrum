"""WRITE and DRAW: the only two board tools Grok Live Voice may call."""
from __future__ import annotations

import json

import pytest

from app.board.service import BoardService
from app.board.tools import (
    BoardTools,
    DRAW_TOOL_NAME,
    WRITE_TOOL_NAME,
    tool_schemas,
)
from app.db.session import session_scope
from app.drawing.contracts import DrawingResult
from app.drawing.errors import DrawingGenerationError


class _FakeDrawing:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.requests = []

    async def generate(self, request, *, on_partial_svg=None):
        self.requests.append(request)
        self.on_partial_svg = on_partial_svg
        if self.fail:
            raise DrawingGenerationError("the illustration model failed")
        return DrawingResult(
            drawing_id=request.drawing_id,
            svg_content=(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
                '<line x1="10" y1="10" x2="200" y2="120" stroke="#00D9FF" stroke-width="4"/>'
                '<text x="20" y="160" fill="#FFD740" font-size="24">Force</text>'
                "</svg>"
            ),
            view_box="0 0 800 500",
            element_count=2,
            content_hash="a" * 16,
        )


def test_exactly_two_tool_schemas() -> None:
    schemas = tool_schemas()
    names = [schema["name"] for schema in schemas]
    assert names == [WRITE_TOOL_NAME, DRAW_TOOL_NAME]
    for schema in schemas:
        assert schema["type"] == "function"
        assert schema["parameters"]["type"] == "object"
        assert schema["parameters"].get("additionalProperties") is False


async def test_write_persists_structured_blocks(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    blocks = [
        {"kind": "heading", "text": "Newton's Second Law"},
        {
            "kind": "paragraph",
            "text": "Force equals mass times acceleration",
        },
        {"kind": "equation", "latex": "F = m a"},
        {
            "kind": "bullet_list",
            "items": ["Force is a vector", "Mass resists acceleration"],
        },
    ]
    async with session_scope() as db:
        results = [
            await tools.execute(
                db, lesson["id"], WRITE_TOOL_NAME, json.dumps({"blocks": [block]})
            )
            for block in blocks
        ]
    assert all(result["ok"] for result in results), results
    assert sum(len(result["events"]) for result in results) == 4
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    assert len(events) == 4
    positions = [
        (record.payload.get("position") or {}) for record in events
    ]
    assert all(p.get("y", 1.0) + 0.01 <= 1.0 for p in positions)
    assert positions[-1]["y"] > positions[0]["y"]
    assert all((record.payload or {}).get("coordinate_space") == "world" for record in events)


async def test_write_advances_world_when_column_is_full(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    block = {"kind": "paragraph", "text": " ".join(["long explanation"] * 6)}
    async with session_scope() as db:
        for round_index in range(12):
            result = await tools.execute(
                db,
                lesson["id"],
                WRITE_TOOL_NAME,
                json.dumps({"blocks": [block], "group_id": f"round-$round_index"}),
            )
            assert result["ok"], result
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    xs = [record.payload["position"]["x"] for record in events]
    assert max(xs) > 0.62  # the world grew to the right of the first column
    assert all(record.payload["position"]["y"] + record.payload["size"]["h"] <= 1.0 for record in events)


async def test_write_rejects_invalid_block_without_persisting(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    async with session_scope() as db:
        result = await tools.execute(
            db,
            lesson["id"],
            WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "equation"}]}),
        )
        events = await BoardService().get_events(db, lesson["id"])
    assert result["ok"] is False
    assert result["error"] == "invalid_arguments"
    assert events == []


async def test_write_table_maps_to_native_table_event(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    arguments = json.dumps(
        {
            "blocks": [
                {
                    "kind": "table",
                    "columns": [{"label": "Quantity"}, {"label": "Value"}],
                    "rows": [
                        [{"text": "mass", "header": True}, {"text": "2 kg"}],
                        [{"text": "force"}, {"latex": "F=ma"}],
                    ],
                }
            ]
        }
    )
    async with session_scope() as db:
        result = await tools.execute(db, lesson["id"], WRITE_TOOL_NAME, arguments)
    assert result["ok"], result
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    assert events[0].type == "write_table"
    assert events[0].payload["column_count"] == 2
    assert events[0].payload["row_count"] == 2


async def test_draw_persists_sanitized_svg_region(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    drawing = _FakeDrawing()
    tools = BoardTools(BoardService(), drawing=drawing)
    arguments = json.dumps(
        {
            "description": "A box pushed to the right by a force arrow, labelled Force.",
            "labels": ["Force"],
            "detail": "medium",
        }
    )
    async with session_scope() as db:
        result = await tools.execute(db, lesson["id"], DRAW_TOOL_NAME, arguments)
    assert result["ok"], result
    assert drawing.requests and drawing.requests[0].labels == ["Force"]
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    assert len(events) == 1
    event = events[0]
    assert event.type == "svg_illustration"
    assert event.payload["svg"].startswith("<svg")
    assert event.payload["coordinate_space"] == "world"
    assert 0.0 <= event.payload["position"]["y"] <= 1.0
    assert event.payload["position"]["y"] + event.payload["size"]["h"] <= 1.0


async def test_draw_failure_persists_nothing(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService(), drawing=_FakeDrawing(fail=True))
    async with session_scope() as db:
        result = await tools.execute(
            db,
            lesson["id"],
            DRAW_TOOL_NAME,
            json.dumps({"description": "A simple free-body diagram with arrows."}),
        )
        events = await BoardService().get_events(db, lesson["id"])
    assert result["ok"] is False
    assert result["error"] == "drawing_failed"
    assert events == []


async def test_write_then_draw_do_not_overlap(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService(), drawing=_FakeDrawing())
    async with session_scope() as db:
        write = await tools.execute(
            db,
            lesson["id"],
            WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "paragraph", "text": "Momentum is mass times velocity."}]}),
        )
        draw = await tools.execute(
            db,
            lesson["id"],
            DRAW_TOOL_NAME,
            json.dumps({"description": "A moving cart with a velocity arrow.", "labels": ["v"]}),
        )
    assert write["ok"] and draw["ok"], (write, draw)
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    boxes = [
        (e.payload["position"]["x"], e.payload["position"]["y"], e.payload["size"]["w"], e.payload["size"]["h"])
        for e in events
    ]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (
                a[0] < b[0] + b[2] - 1e-6
                and b[0] < a[0] + a[2] - 1e-6
                and a[1] < b[1] + b[3] - 1e-6
                and b[1] < a[1] + a[3] - 1e-6
            ), (a, b)


async def test_heading_cap_downgrades_extra_headings(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    async with session_scope() as db:
        for index in range(4):
            result = await tools.execute(
                db,
                lesson["id"],
                WRITE_TOOL_NAME,
                json.dumps({"blocks": [{"kind": "heading", "text": f"Heading number {index}"}]}),
            )
            assert result["ok"], result
    async with session_scope() as db:
        events = await BoardService().get_events(db, lesson["id"])
    types = [event.type for event in events]
    assert types.count("write_heading") == 2
    assert types.count("write_text") == 2


async def test_board_rejects_paragraphs_and_extra_formulas(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    long_paragraph = json.dumps(
        {
            "blocks": [
                {
                    "kind": "paragraph",
                    "text": "This is a full paragraph that belongs in speech, not on the board. " * 3,
                }
            ]
        }
    )
    async with session_scope() as db:
        rejected = await tools.execute(db, lesson["id"], WRITE_TOOL_NAME, long_paragraph)
        two_equations = await tools.execute(
            db,
            lesson["id"],
            WRITE_TOOL_NAME,
            json.dumps(
                {
                    "blocks": [
                        {"kind": "equation", "latex": "a^2 + b^2 = c^2"},
                        {"kind": "equation", "latex": "E = mc^2"},
                    ]
                }
            ),
        )
        too_many = await tools.execute(
            db,
            lesson["id"],
            WRITE_TOOL_NAME,
            json.dumps(
                {"blocks": [{"kind": "paragraph", "text": f"term {i}"} for i in range(5)]}
            ),
        )
        events = await BoardService().get_events(db, lesson["id"])
    assert rejected["ok"] is False
    assert "too long" in rejected["message"]
    assert two_equations["ok"] is False
    assert two_equations["error"] == "invalid_arguments"
    assert too_many["ok"] is False
    assert events == []


async def test_board_accepts_one_short_formula_per_call(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    async with session_scope() as db:
        first = await tools.execute(
            db, lesson["id"], WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "equation", "latex": r"\frac{1}{2} + \frac{1}{3}"}]}),
        )
        second = await tools.execute(
            db, lesson["id"], WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "equation", "latex": r"= \frac{5}{6}"}]}),
        )
    assert first["ok"] and second["ok"]
    assert len(first["events"]) == 1
    assert len(second["events"]) == 1


async def test_duplicate_heading_is_written_once(make_lesson, seeded_student) -> None:
    lesson = await make_lesson(seeded_student)
    tools = BoardTools(BoardService())
    async with session_scope() as db:
        first = await tools.execute(
            db, lesson["id"], WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "heading", "text": "Newton's Second Law"}]}),
        )
        second = await tools.execute(
            db, lesson["id"], WRITE_TOOL_NAME,
            json.dumps({"blocks": [{"kind": "heading", "text": "newton's second law"}]}),
        )
        events = await BoardService().get_events(db, lesson["id"])
    assert first["ok"] and second["ok"]
    types = [event.type for event in events]
    assert types.count("write_heading") == 1
    assert types.count("write_text") == 1
