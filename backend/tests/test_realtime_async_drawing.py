"""Illustration tools are removed: the realtime tutor writes text only.

The former async SVG drawing pipeline is no longer reachable from the model.
Saved lessons still render their stored SVG events in Flutter, but no tool
call can create new illustrations.
"""
from __future__ import annotations

import pytest

from app.board.registry import ToolRegistry
from app.board.schemas import TOOL_SPECS_BY_NAME, public_openai_tool_schemas
from app.db.session import session_scope
from app.realtime.hub import BOARD_TOOL_NAMES, DRAWING_TOOL_NAMES


def test_public_schemas_exclude_illustration_tools() -> None:
    names = {s["function"]["name"] for s in public_openai_tool_schemas()}
    assert "write_on_board" in names
    for forbidden in ("illustrate_on_board", "request_svg_illustration", "create_board_visual"):
        assert forbidden not in names
        assert forbidden not in TOOL_SPECS_BY_NAME


def test_hub_has_no_drawing_fast_path() -> None:
    assert DRAWING_TOOL_NAMES == frozenset()
    assert "illustrate_on_board" not in BOARD_TOOL_NAMES
    assert BOARD_TOOL_NAMES == frozenset({"write_on_board", "board_write_on_board"})


@pytest.mark.asyncio
async def test_registry_rejects_removed_illustration_tool() -> None:
    registry = ToolRegistry()
    async with session_scope() as db:
        result = await registry.execute_structured(
            db,
            "lesson-text-only",
            "illustrate_on_board",
            {"visual_brief": "Draw a forces diagram"},
        )
    assert result["ok"] is False
    assert result["error"] == "unknown_tool"
