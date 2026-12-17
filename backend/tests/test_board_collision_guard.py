"""Commit-time collision guard for explicitly positioned board elements.

The layout manager decides positions for tool calls, but some paths decide a
position earlier (illustration region reserved before generation, inline
authored plans, legacy direct drawing tools). The guard re-validates at commit
time so a stale position can never be persisted on top of unrelated content.
"""
from __future__ import annotations

import pytest

from app.board.service import BoardService, BoardValidationError
from app.db.session import session_scope


async def test_append_relocates_an_explicit_position_that_collides(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    service = BoardService()
    payload = {
        "text": "first line",
        "position": {"x": 0.1, "y": 0.1},
        "size": {"w": 0.4, "h": 0.1},
    }
    async with session_scope() as db:
        first = await service.append_event(
            db, lesson["id"], "write_text", dict(payload)
        )
        second = await service.append_event(
            db, lesson["id"], "write_text", {**payload, "text": "second line"}
        )
    assert second.payload["position"]["y"] > first.payload["position"]["y"]
    assert second.payload["position"]["x"] == pytest.approx(
        first.payload["position"]["x"]
    )


async def test_append_fills_missing_text_size_and_max_width(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    service = BoardService()
    async with session_scope() as db:
        record = await service.append_event(
            db,
            lesson["id"],
            "write_text",
            {"text": "A line that only carries a position.", "position": {"x": 0.1, "y": 0.5}},
        )
    assert record.payload["size"]["w"] > 0
    assert record.payload["size"]["h"] > 0
    assert record.payload["max_width"] == pytest.approx(record.payload["size"]["w"])


async def test_append_rejects_when_the_workspace_is_full(
    make_lesson, seeded_student, seed_board
) -> None:
    lesson = await make_lesson(seeded_student)
    await seed_board(
        lesson["id"],
        [
            {
                "type": "write_text",
                "element_id": "filler",
                "payload": {
                    "text": "fills the whole workspace",
                    "position": {"x": 0.04, "y": 0.045},
                    "size": {"w": 0.92, "h": 0.91},
                },
            }
        ],
    )
    service = BoardService()
    async with session_scope() as db:
        with pytest.raises(BoardValidationError) as excinfo:
            await service.append_event(
                db,
                lesson["id"],
                "write_text",
                {
                    "text": "no room",
                    "position": {"x": 0.1, "y": 0.1},
                    "size": {"w": 0.2, "h": 0.1},
                },
            )
    assert excinfo.value.code == "no_board_space"
