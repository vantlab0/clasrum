"""Fresh pages: a full text column allocates the next page, never erases.

When the next block cannot fit the active page's remaining writing area,
the backend persists a page-transition event and writes on the new page.
Nothing is erased: every previous page stays intact in history.
"""
from __future__ import annotations

import pytest

from app.board.registry import ToolRegistry
from app.board.service import EVENT_ERASE_ELEMENT, BoardService
from app.db.constants import BoardEventSource
from app.db.session import session_scope


@pytest.mark.asyncio
async def test_board_write_allocates_fresh_pages_and_keeps_everything(seeded_student, make_lesson):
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

    # A full page allocates a fresh page: page-transition clears only --
    # no element is ever erased to make room.
    transitions = [
        event for event in events
        if event.type == "clear" and (event.payload or {}).get("page_transition") is True
    ]
    assert transitions, "a full text column must allocate a fresh page"
    assert all(event.source == BoardEventSource.SYSTEM for event in transitions)
    assert not [event for event in events if event.type == EVENT_ERASE_ELEMENT]
    assert not [
        event for event in events
        if event.type == "clear" and (event.payload or {}).get("page_transition") is not True
    ]

    # The definition is still live on the first page (nothing was erased).
    live_definitions = [
        element
        for element in document["elements"]
        if element.get("removed_at_sequence") is None
        and (element.get("payload") or {}).get("style") == "definition"
    ]
    assert live_definitions, "page transitions must preserve earlier pages"
    assert live_definitions[0].get("page_index") == 0

    # The newest teaching line made it onto a later page.
    active_page = int(document.get("active_page") or 0)
    assert active_page >= 1
    live_texts = [
        (element.get("payload") or {}).get("text")
        for element in document["elements"]
        if element.get("removed_at_sequence") is None
        and int(element.get("page_index") or 0) == active_page
    ]
    assert "Teaching line 39" in live_texts
    assert [page["page_index"] for page in document["pages"]] == list(range(active_page + 1))
