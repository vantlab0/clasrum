"""Board domain: the tutor's blackboard (event-sourced, replayable).

The board is one continuous horizontal world with a fixed vertical height.
The only tools exposed to Grok Live Voice are ``write_to_board`` and
``draw_on_board`` (see :mod:`app.board.tools`).
"""
from __future__ import annotations

from app.board.service import (
    BOARD_EVENT_TYPES,
    BoardError,
    BoardEventPublisher,
    BoardEventRecord,
    BoardService,
    BoardValidationError,
    UnknownElementError,
    active_elements,
    apply_event_to_document,
    empty_document,
)
from app.board.tools import (
    BoardTools,
    DRAW_TOOL_NAME,
    TOOL_SPECS,
    WRITE_TOOL_NAME,
    tool_schemas,
)

# Backward-compatible alias for code written against the old registry name.
ToolRegistry = BoardTools

__all__ = [
    "BOARD_EVENT_TYPES",
    "BoardError",
    "BoardEventPublisher",
    "BoardEventRecord",
    "BoardService",
    "BoardTools",
    "BoardValidationError",
    "DRAW_TOOL_NAME",
    "TOOL_SPECS",
    "ToolRegistry",
    "UnknownElementError",
    "WRITE_TOOL_NAME",
    "active_elements",
    "apply_event_to_document",
    "empty_document",
    "tool_schemas",
]
