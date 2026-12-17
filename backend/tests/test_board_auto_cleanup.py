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

    # A full workspace allocates fresh workspace to the right: page-transition
    # clears only -- no element is ever erased to make room.
    transitions = [
        event for event in events
        if event.type == "clear" and (event.payload or {}).get("page_transition") is True
    ]
    assert transitions, "a full text lane must allocate fresh workspace"
    assert all(event.source == BoardEventSource.SYSTEM for event in transitions)
    assert not [event for event in events if event.type == EVENT_ERASE_ELEMENT]
    assert not [
        event for event in events
        if event.type == "clear" and (event.payload or {}).get("page_transition") is not True
    ]

    # Continuous world: every allocation carries a monotonic origin and the
    # resolved document agrees with what was persisted on the event stream.
    from app.board.layout import world_origins

    origins = [
        float(event.payload["world_origin_x"])
        for event in transitions
        if (event.payload or {}).get("world_origin_x") is not None
    ]
    assert len(origins) == len(transitions), "every allocation persists its world origin"
    assert origins == sorted(origins)
    assert all(origin > 0 for origin in origins)
    resolved = world_origins(document)
    for event in transitions:
        to_page = int(event.payload["to_page"])
        assert resolved[to_page] == float(event.payload["world_origin_x"])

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


@pytest.mark.asyncio
async def test_illustration_reservation_allocates_fresh_page_when_full(seeded_student, make_lesson):
    """A visual that cannot fit the active page gets a fresh page instead
    of a silent no_space failure (same page-fit system as text)."""
    from types import SimpleNamespace

    lesson = await make_lesson(seeded_student, topic="Geometry", subject="Mathematics")
    registry = ToolRegistry(board=BoardService())

    async with session_scope() as db:
        for index in range(40):
            result = await registry.execute_structured(
                db,
                lesson["id"],
                "write_on_board",
                {
                    "text": f"Filler line {index} for a full page",
                    "style": "body",
                    "position": "next_line",
                    "writing_style": "instant",
                },
                source="qwen_tool",
            )
            assert result["ok"] is True, result
        transitions_before = len([
            e for e in await BoardService().get_events(db, lesson["id"])
            if e.type == "clear" and (e.payload or {}).get("page_transition") is True
        ])

        reservation = await registry.prepare_board_visual(
            db,
            lesson["id"],
            SimpleNamespace(visual_brief="a labelled right-angle triangle", context={}),
            source="qwen_tool",
            animate=True,
            format="svg",
        )
        # prepare_board_visual returns a VisualReservation on success (not
        # an ok:false dict); the region must sit on a page with room.
        assert not (isinstance(reservation, dict) and reservation.get("ok") is False), reservation
        region = reservation.region  # type: ignore[attr-defined]
        assert region[2] > 0 and region[3] > 0

        events = await BoardService().get_events(db, lesson["id"])
        document = await BoardService().reconstruct_document(db, lesson["id"])
    transitions = [
        e for e in events
        if e.type == "clear" and (e.payload or {}).get("page_transition") is True
    ]
    # At least the transition(s) from filling the page exist; crucially the
    # reservation succeeded rather than returning no_space.
    assert len(transitions) >= transitions_before >= 1
    assert int(document.get("active_page") or 0) >= 1
