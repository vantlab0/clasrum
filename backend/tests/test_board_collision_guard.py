"""Commit-time collision guard for explicitly positioned board elements.

The world layout manager decides positions for tool calls, but some paths
decide a position earlier (an illustration region reserved before generation,
an inline authored plan, a legacy direct drawing tool). The guard re-validates
at commit time so a stale position can never be persisted on top of unrelated
content - and the continuous world never rejects content for being "full": it
relocates to the next free region to the right.
"""
from __future__ import annotations

import pytest

from app.board.layout import Rect, build_layout_state
from app.board.service import BoardService
from app.db.session import session_scope


def _overlaps(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["w"] - 1e-6
        and b["x"] < a["x"] + a["w"] - 1e-6
        and a["y"] < b["y"] + b["h"] - 1e-6
        and b["y"] < a["y"] + a["h"] - 1e-6
    )


async def test_append_relocates_an_explicit_position_that_collides(
    make_lesson, seeded_student
) -> None:
    lesson = await make_lesson(seeded_student)
    service = BoardService()
    payload = {
        "text": "first line",
        "coordinate_space": "world",
        "position": {"x": 0.1, "y": 0.1},
        "size": {"w": 0.4, "h": 0.1},
    }
    async with session_scope() as db:
        first = await service.append_event(db, lesson["id"], "write_text", dict(payload))
        second = await service.append_event(
            db, lesson["id"], "write_text", {**payload, "text": "second line"}
        )
    first_box = {**first.payload["position"], **first.payload["size"]}
    second_box = {**second.payload["position"], **second.payload["size"]}
    assert not _overlaps(first_box, second_box)
    assert (
        second.payload["position"]["y"] > first.payload["position"]["y"]
        or second.payload["position"]["x"] > first.payload["position"]["x"]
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
            {
                "text": "A line that only carries a position.",
                "coordinate_space": "world",
                "position": {"x": 0.1, "y": 0.5},
            },
        )
    assert record.payload["size"]["w"] > 0
    assert record.payload["size"]["h"] > 0
    assert record.payload["max_width"] == pytest.approx(record.payload["size"]["w"])


async def test_world_extends_right_when_the_first_region_is_full(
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
                    "text": "fills the first region",
                    "coordinate_space": "world",
                    "position": {"x": 0.04, "y": 0.045},
                    "size": {"w": 0.92, "h": 0.9},
                },
            }
        ],
    )
    service = BoardService()
    async with session_scope() as db:
        record = await service.append_event(
            db,
            lesson["id"],
            "write_text",
            {
                "text": "continues in the next region",
                "coordinate_space": "world",
                "position": {"x": 0.1, "y": 0.1},
                "size": {"w": 0.2, "h": 0.1},
            },
        )
    assert record.payload["position"]["x"] >= 0.92
    assert record.payload["position"]["y"] <= 0.9


async def test_layout_state_projects_legacy_pages_into_world() -> None:
    document = {
        "elements": [
            {
                "element_id": "a",
                "type": "write_text",
                "position": {"x": 0.1, "y": 0.1},
                "size": {"w": 0.3, "h": 0.1},
                "payload": {"text": "legacy page zero"},
            },
            {
                "element_id": "b",
                "type": "write_text",
                "page_index": 1,
                "position": {"x": 0.1, "y": 0.1},
                "size": {"w": 0.3, "h": 0.1},
                "payload": {"text": "legacy page one"},
            },
        ],
        "pages": [{"page_index": 0}, {"page_index": 1, "world_origin_x": 0.8}],
    }
    state = build_layout_state(document)
    rects = {entry.element_id: entry.rect for entry in state.entries}
    assert rects["b"].x > rects["a"].x2
    assert rects["a"].y == pytest.approx(rects["b"].y)
    assert all(0.0 <= rect.y <= 1.0 for rect in rects.values())


def test_rect_never_clamps_x_to_one_viewport() -> None:
    rect = Rect(4.2, 0.5, 0.4, 0.2).clamp_to_board()
    assert rect.x == pytest.approx(4.2)
    assert rect.y + rect.h <= 1.0
