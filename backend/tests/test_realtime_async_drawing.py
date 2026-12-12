"""Illustration tools are exposed to the realtime tutor via a fast-ack path.

The hub acknowledges illustrate_on_board immediately and generates the SVG in a
background task; the registry keeps a synchronous fallback for other callers.
"""
from __future__ import annotations

import pytest

from app.board.registry import ToolRegistry
from app.board.schemas import TOOL_SPECS_BY_NAME, public_openai_tool_schemas
from app.db.session import session_scope
from app.realtime.hub import BOARD_TOOL_NAMES, DRAWING_TOOL_NAMES


def test_public_schemas_expose_illustration_tool() -> None:
    names = {s["function"]["name"] for s in public_openai_tool_schemas()}
    assert "write_on_board" in names
    assert "illustrate_on_board" in names
    assert "illustrate_on_board" in TOOL_SPECS_BY_NAME
    for legacy in ("request_svg_illustration", "create_board_visual"):
        assert legacy not in names


def test_hub_has_drawing_fast_path() -> None:
    assert DRAWING_TOOL_NAMES == frozenset({"illustrate_on_board"})
    assert "illustrate_on_board" not in BOARD_TOOL_NAMES
    assert BOARD_TOOL_NAMES == frozenset({"write_on_board", "board_write_on_board"})


def test_parse_arguments_repairs_truncated_manifest_json() -> None:
    # Production Qwen manifest arguments for interrupted responses can miss
    # closing quote/braces; the registry parser must recover the object
    # instead of rejecting the call (which discarded tutor audio).
    truncated_brief = (
        '{"visual_brief": "A simple diagram of a water molecule (H2O). '
        "Label the bonds as 'shared electrons'.\""
    )
    parsed = ToolRegistry._parse_arguments(truncated_brief)
    assert parsed is not None
    assert "water molecule" in parsed["visual_brief"]

    truncated_mid_string = '{"visual_brief": "A simple diagram of an atom with lab'
    parsed_mid = ToolRegistry._parse_arguments(truncated_mid_string)
    assert parsed_mid is not None
    assert parsed_mid["visual_brief"].endswith("lab")

    truncated_nested = '{"visual_brief": "diagram", "context": {"region_hint": "full"'
    parsed_nested = ToolRegistry._parse_arguments(truncated_nested)
    assert parsed_nested is not None
    assert parsed_nested["context"] == {"region_hint": "full"}

    assert ToolRegistry._parse_arguments("not json at all") is None


@pytest.mark.asyncio
async def test_registry_rejects_invalid_illustration_args() -> None:
    registry = ToolRegistry()
    async with session_scope() as db:
        result = await registry.execute_structured(
            db,
            "lesson-illustration",
            "illustrate_on_board",
            {},
        )
    assert result["ok"] is False
    assert result["error"] == "invalid_arguments"
