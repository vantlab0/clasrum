"""Continuous horizontal world layout: growth, fixed height, no overlap."""
from __future__ import annotations

import pytest

from app.board.layout import (
    BlackboardLayoutManager,
    LayoutConfig,
    Rect,
    WORLD_MARGIN_X,
    build_layout_state,
    estimate_text_size,
)
from app.board.world import LEGACY_ASPECT, project_document


def _place_many(manager: BlackboardLayoutManager, count: int, height: float = 0.16) -> list[Rect]:
    rects: list[Rect] = []
    for index in range(count):
        result = manager.place_element(
            "text",
            width=0.5,
            height=height,
            payload={"text": f"paragraph {index} " + "word " * 20, "style": "body"},
        )
        assert result.ok and result.rect is not None
        rects.append(result.rect)
    return rects


def _overlaps(a: Rect, b: Rect) -> bool:
    return a.intersects(b)


def test_world_grows_right_and_never_vertically() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    rects = _place_many(manager, 20)
    assert max(rect.y2 for rect in rects) <= 1.0 + 1e-6
    assert min(rect.y for rect in rects) >= 0.0
    # Twenty blocks cannot fit one column: the world must have advanced.
    assert max(rect.x2 for rect in rects) > 1.0
    # Every block is strictly to the right of the region before it or below
    # the previous one - never back at the top of the first column.
    assert rects[-1].x > rects[0].x


def test_world_placement_never_overlaps() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    rects = _place_many(manager, 30, height=0.11)
    for i, a in enumerate(rects):
        for b in rects[i + 1 :]:
            assert not _overlaps(a, b), (a, b)


def test_visual_can_sit_beside_its_explanation() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    text = manager.place_element(
        "text",
        width=0.35,
        height=0.30,
        payload={"text": "A force changes momentum.", "style": "body"},
        element_id="el_text",
    )
    assert text.ok and text.rect is not None
    # Make the text a real persisted element so the visual can anchor on it.
    manager.document = {
        "elements": [
            {
                "element_id": "el_text",
                "type": "write_text",
                "position": {"x": text.rect.x, "y": text.rect.y},
                "size": {"w": text.rect.w, "h": text.rect.h},
                "payload": {"text": "A force changes momentum."},
                "world_space": True,
            }
        ]
    }
    manager.refresh(manager.document)
    visual = manager.place_element(
        "illustration",
        width=0.42,
        height=0.28,
        related_to="el_text",
    )
    assert visual.ok and visual.rect is not None
    assert not _overlaps(visual.rect, text.rect)
    # Placement may be beside or below depending on measured width; both are valid
    # as long as the visual does not overlap the explanation.
    assert visual.rect.x >= text.rect.x2 or visual.rect.y >= text.rect.y - 0.01


def test_existing_reservations_are_obstacles() -> None:
    reserved = Rect(0.035, 0.045, 0.62, 0.30)
    manager = BlackboardLayoutManager({"elements": []}, extra_occupied=[reserved])
    result = manager.place_element("text", width=0.5, height=0.2, payload={"text": "next"})
    assert result.ok and result.rect is not None
    assert not _overlaps(result.rect, reserved)


def test_legacy_document_is_projected_deterministically() -> None:
    document = {
        "elements": [
            {
                "element_id": "legacy",
                "type": "write_text",
                "position": {"x": 0.25, "y": 0.1},
                "size": {"w": 0.5, "h": 0.1},
                "payload": {"text": "old lesson"},
            }
        ],
        "pages": [{"page_index": 0, "world_origin_x": 0.0}],
    }
    projected = project_document(document)
    element = projected["elements"][0]
    assert element["position"]["x"] == pytest.approx(0.25 * LEGACY_ASPECT, abs=1e-3)
    assert element["size"]["w"] == pytest.approx(0.5 * LEGACY_ASPECT, abs=1e-3)
    assert element["position"]["y"] == pytest.approx(0.1)
    # Idempotent.
    again = project_document(projected)
    assert again["elements"][0]["position"] == element["position"]


def test_text_estimation_is_in_height_units() -> None:
    width, height = estimate_text_size("x " * 120, "body")
    assert width <= 0.62 + 1e-6
    assert height > 0.05
    # A short heading is narrower than the full column.
    short_w, _ = estimate_text_size("Hi", "h2")
    assert short_w < 0.3


def test_config_has_no_page_width() -> None:
    config = LayoutConfig()
    assert config.height == 1.0
    assert config.safe_height < 1.0
    assert not hasattr(config, "width")


def test_layout_state_cursor_is_durable_from_payload() -> None:
    document = {
        "elements": [
            {
                "element_id": "a",
                "type": "write_text",
                "position": {"x": 0.035, "y": 0.045},
                "size": {"w": 0.5, "h": 0.1},
                "created_sequence": 1,
                "payload": {"layout_cursor": {"x": 0.035, "y": 0.2}},
                "world_space": True,
            }
        ]
    }
    state = build_layout_state(document)
    assert state.cursor_x == pytest.approx(0.035)
    assert state.cursor_y == pytest.approx(0.2)


def test_measured_bounds_keep_next_block_under_the_real_ink() -> None:
    """The client's painted bounds, not the conservative estimate, decide
    whether a column is full. An over-reserved heading used to push the next
    paragraph far below it (or into a new region)."""
    from app.board.layout import current_measured_bounds

    document = {
        "elements": [
            {
                "element_id": "el_heading",
                "type": "write_heading",
                "position": {"x": 0.035, "y": 0.045},
                "size": {"w": 0.62, "h": 0.40},
                "payload": {"text": "A heading", "style": "heading"},
                "created_sequence": 1,
                "removed_at_sequence": None,
            },
            {
                "element_id": "el_lower",
                "type": "write_text",
                "position": {"x": 0.035, "y": 0.60},
                "size": {"w": 0.62, "h": 0.20},
                "payload": {"text": "lower block", "style": "body"},
                "created_sequence": 2,
                "removed_at_sequence": None,
            },
        ]
    }
    token = current_measured_bounds.set(
        {"el_heading": Rect(0.05, 0.05, 0.30, 0.06)}
    )
    try:
        manager = BlackboardLayoutManager(document)
        result = manager.place_element(
            "text",
            width=0.5,
            height=0.2,
            payload={"text": "next paragraph", "style": "body"},
        )
    finally:
        current_measured_bounds.reset(token)

    assert result.ok and result.rect is not None
    assert result.rect.y < 0.3, "placed under the measured heading ink, not the reservation"


def test_heading_moves_to_next_region_instead_of_being_stranded() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    filler = manager.place_element(
        "text",
        width=0.62,
        height=0.75,
        payload={"text": "filler " * 40, "style": "body"},
    )
    assert filler.ok and filler.rect is not None

    heading = manager.place_element(
        "write_heading",
        height=0.12,
        payload={"text": "Section title", "style": "heading"},
    )
    assert heading.ok and heading.rect is not None
    assert heading.rect.x > filler.rect.x, "heading must not sit at the bottom of the old column"

    body = manager.place_element(
        "text",
        width=0.5,
        height=0.10,
        payload={"text": "Content introduced by the heading", "style": "body"},
    )
    assert body.ok and body.rect is not None
    assert body.rect.x == heading.rect.x, "body follows its heading in the same region"
    assert body.rect.y > heading.rect.y


def test_heading_in_empty_column_does_not_open_a_new_region() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    heading = manager.place_element(
        "write_heading",
        height=0.75,
        payload={"text": "First title", "style": "heading"},
    )

    assert heading.ok and heading.rect is not None
    assert heading.rect.x == pytest.approx(WORLD_MARGIN_X)
