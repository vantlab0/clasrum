"""Smart erasing: a full text column removes old ordinary lines only.

Definitions, headings, equations, highlighted and bold text are preserved.
The board is never cleared wholesale just because it is full.
"""
from __future__ import annotations

import pytest

from app.board.registry import ToolRegistry
from app.board.service import EVENT_ERASE_ELEMENT, BoardService
from app.db.constants import BoardEventSource
from app.db.session import session_scope


@pytest.mark.asyncio
async def test_board_write_smart_erases_old_lines_and_keeps_definitions(seeded_student, make_lesson):
    lesson = await make_lesson(seeded_student, topic="Cell Biology", subject="Biology")
    registry = ToolRegistry(board=BoardService())

    async with session_scope() as db:
        # An important definition written first must survive smart erasing.
        definition = await registry.execute_structured(
            db,
            lesson["id"],
            "write_on_board",
            {
                "text": "Photosynthesis: plants convert light into chemical energy.",
                "style": "definition",
                "position": "next_line",
                "writing_style": "instant",
            },
            source="qwen_tool",
        )
        assert definition["ok"] is True, definition

        for index in range(40):
            result = await registry.execute_structured(
                db,
                lesson["id"],
                "write_on_board",
                {
                    "text": f"Teaching line {index}",
                    "style": "body",
                    "position": "next_line",
                    "writing_style": "instant",
                },
                source="qwen_tool",
            )
            assert result["ok"] is True, result

        events = await BoardService().get_events(db, lesson["id"])
        document = await BoardService().reconstruct_document(db, lesson["id"])

    # No whole-board clear: smart erasing used per-element erases instead.
    assert not [event for event in events if event.type == "clear"]
    erases = [event for event in events if event.type == EVENT_ERASE_ELEMENT]
    assert erases, "a full text column must smart-erase oldest ordinary lines"
    assert all(event.source == BoardEventSource.SYSTEM for event in erases)

    # The definition is still live (not erased).
    live_definitions = [
        element
        for element in document["elements"]
        if element.get("removed_at_sequence") is None
        and (element.get("payload") or {}).get("style") == "definition"
    ]
    assert live_definitions, "smart erasing must preserve definitions"

    # The newest teaching line made it onto the board.
    live_texts = [
        (element.get("payload") or {}).get("text")
        for element in document["elements"]
        if element.get("removed_at_sequence") is None
    ]
    assert "Teaching line 39" in live_texts
