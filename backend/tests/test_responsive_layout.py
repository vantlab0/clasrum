"""Responsive world layout profiles: distribution, bounds and parity."""
from __future__ import annotations

import pytest

from app.board import layout
from app.board.layout import BlackboardLayoutManager, LayoutProfile

VIEWPORTS = [
    (640, 360),
    (740, 360),
    (844, 390),
    (915, 412),
    (1024, 600),
    (768, 1024),
    (1024, 768),
    (1440, 900),
]


def _place_all(width: int, height: int) -> tuple[list[dict], LayoutProfile, layout.LayoutConfig]:
    profile = LayoutProfile.from_viewport(width, height)
    token = layout.current_layout_profile.set(profile)
    try:
        manager = BlackboardLayoutManager({"elements": []})
        placed = []
        placed.append(manager.place_payload(
            {"text": "Newton's Second Law", "level": 2, "style": "heading"}, kind="write_heading"))
        placed.append(manager.place_payload(
            {"text": "The net force on an object equals its mass times its acceleration. "
                     "This relationship connects pushes, pulls and observed motion.",
             "style": "body"}, kind="write_text"))
        placed.append(manager.place_payload(
            {"latex": r"F = m\\,a"}, kind="write_equation"))
        placed.append(manager.place_payload(
            {"items": ["Force is a vector", "Mass resists acceleration",
                       "Doubling force doubles acceleration"], "style": "bullet"},
            kind="write_bullet_list"))
        visual = manager.place_element(
            "illustration", width=0.42, height=0.30,
            payload={"related_to": "diagram"}, element_id="diagram")
        assert visual.ok and visual.rect is not None
        placed.append({"position": {"x": visual.rect.x, "y": visual.rect.y},
                       "size": {"w": visual.rect.w, "h": visual.rect.h}})
        return placed, profile, manager.config
    finally:
        layout.current_layout_profile.reset(token)


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_responsive_layout_stays_inside_the_board(width: int, height: int) -> None:
    placed, profile, config = _place_all(width, height)
    rects = [
        layout.Rect(
            item["position"]["x"], item["position"]["y"],
            item["size"]["w"], item["size"]["h"],
        )
        for item in placed
    ]
    for rect in rects:
        assert rect.y >= config.top - 1e-6, profile.name
        assert rect.y + rect.h <= config.bottom + 1e-6, profile.name
        assert rect.x >= 0
    for index, first in enumerate(rects):
        for second in rects[index + 1:]:
            assert not first.intersects(second), (profile.name, first, second)


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_prose_uses_the_reading_column_and_bullets_are_not_slivers(
    width: int, height: int
) -> None:
    placed, profile, _ = _place_all(width, height)
    paragraph = placed[1]
    bullets = placed[3]
    assert paragraph["size"]["w"] == pytest.approx(profile.column_width, abs=0.01)
    # Regression: a bullet list used to be reserved at its one-word natural
    # width and then stacked into a tall tower on the client.
    assert bullets["size"]["w"] >= 0.30
    assert bullets["size"]["h"] <= 0.40


def test_mobile_uses_wider_column_and_more_bottom_reserve() -> None:
    _, mobile, mobile_config = _place_all(844, 390)
    _, desktop, desktop_config = _place_all(1440, 900)
    assert mobile.column_width > desktop.column_width
    assert mobile_config.bottom < desktop_config.bottom
    assert mobile.text_scale > desktop.text_scale


def test_desktop_geometry_matches_the_previous_defaults() -> None:
    _, desktop, config = _place_all(1440, 900)
    assert desktop.name == "desktop"
    assert config.margin_x == pytest.approx(0.035)
    assert config.margin_y == pytest.approx(0.045)
    assert config.column_width == pytest.approx(0.62)


def test_illustration_sits_beside_its_explanation_on_wide_boards() -> None:
    placed, profile, _ = _place_all(1440, 900)
    text = placed[1]
    visual = placed[4]
    assert visual["position"]["x"] >= text["position"]["x"] + text["size"]["w"] - 0.01


def test_measured_bounds_tighten_the_next_block() -> None:
    document = {
        "elements": [
            {
                "element_id": "e1",
                "type": "write_text",
                "position": {"x": 0.035, "y": 0.045},
                "size": {"w": 0.62, "h": 0.30},
                "payload": {
                    "text": "already written",
                    "coordinate_space": "world",
                    "layout_cursor": {"x": 0.035, "y": 0.345},
                },
                "world_space": True,
                "created_sequence": 1,
                "removed_at_sequence": None,
            }
        ]
    }
    token = layout.current_measured_bounds.set(
        {"e1": layout.Rect(0.035, 0.045, 0.62, 0.08)}
    )
    try:
        state = layout.build_layout_state(document)
        manager = BlackboardLayoutManager(document)
        result = manager.place_element(
            "text", width=0.5, height=0.08, payload={"text": "next line"}
        )
    finally:
        layout.current_measured_bounds.reset(token)
    assert state.entries[0].rect.h == pytest.approx(0.08)
    assert result.ok and result.rect is not None
    # Continues under the painted ink (0.125) not the 0.345 reservation.
    assert result.rect.y <= 0.045 + 0.08 + manager.config.element_gap + 0.02
