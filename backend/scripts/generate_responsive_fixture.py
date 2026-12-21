"""Generate app/test/fixtures/responsive_layout.json.

Runs the real backend world layout engine for every target viewport, with the
same responsive profile and avatar exclusion the Flutter client reports, and
records the placed board elements. The Flutter geometry test replays them
through the real renderer and verifies measured bounds against reservations.

Run from backend/:
    .venv/bin/python scripts/generate_responsive_fixture.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.board import layout  # noqa: E402
from app.board.layout import BlackboardLayoutManager, LayoutProfile, Rect  # noqa: E402

VIEWPORTS: tuple[tuple[int, int], ...] = (
    (640, 360),
    (740, 360),
    (844, 390),
    (915, 412),
    (1024, 600),
    (768, 1024),
    (1024, 768),
    (1440, 900),
)

OUTPUT = REPO_DIR / "app" / "test" / "fixtures" / "responsive_layout.json"


def avatar_exclusion(width: float, height: float) -> tuple[float, float, float, float]:
    """Mirror of Flutter BoardWorldLayout.avatarExclusion (world units)."""
    aspect = width / height
    avatar_px = min(max(min(width, height) * 0.20, 72.0), 172.0)
    rect_h = min(max(avatar_px / height + 0.03, 0.10), 0.35)
    rect_w = rect_h * 1.15
    x = 0.03 if aspect >= 1.2 else max(0.03, aspect - rect_w - 0.03)
    y = max(0.0, 1.0 - rect_h - 0.02)
    return (x, y, rect_w, rect_h)


def _event_type(index: int) -> str:
    return (
        "write_heading",
        "write_text",
        "write_equation",
        "write_bullet_list",
        "write_text",
        "draw_shape",
        "write_text",
    )[index]


def build_viewport(width: int, height: int) -> dict:
    profile = LayoutProfile.from_viewport(width, height)
    exclusion = avatar_exclusion(width, height)
    token = layout.current_layout_profile.set(profile)
    token_ex = layout.current_exclusion_rect.set(exclusion)
    try:
        manager = BlackboardLayoutManager({"elements": []})
        elements = []

        heading = manager.place_payload(
            {
                "text": "Newton's Second Law of Motion in Three Dimensions",
                "level": 2,
                "style": "heading",
                "color": "blue",
                "underline": True,
            },
            kind="write_heading",
        )
        heading["coordinate_space"] = "world"
        elements.append({"type": "write_heading", "payload": heading})

        paragraph = manager.place_payload(
            {
                "text": "The net force on an object equals its mass times its "
                "acceleration. This single relationship connects pushes, pulls "
                "and the motion you can actually observe.",
                "style": "body",
                "color": "primary",
            },
            kind="write_text",
        )
        paragraph["coordinate_space"] = "world"
        elements.append({"type": "write_text", "payload": paragraph})

        equation = manager.place_payload(
            {"latex": r"F = m\,a", "color": "yellow"},
            kind="write_equation",
        )
        equation["coordinate_space"] = "world"
        elements.append({"type": "write_equation", "payload": equation})

        bullets = manager.place_payload(
            {
                "items": [
                    "Force is a vector: direction matters",
                    "Mass resists acceleration",
                    "Doubling the force doubles the acceleration",
                ],
                "style": "bullet",
                "marker_color": "yellow",
            },
            kind="write_bullet_list",
        )
        bullets["coordinate_space"] = "world"
        elements.append({"type": "write_bullet_list", "payload": bullets})

        explanation = manager.place_payload(
            {
                "text": "Worked example: a 2 kg block under a 10 N net force "
                "accelerates at 5 m/s².",
                "style": "body",
            },
            kind="write_text",
        )
        explanation["coordinate_space"] = "world"
        elements.append({"type": "write_text", "payload": explanation})

        visual = manager.place_element(
            "illustration",
            width=0.42,
            height=0.30,
            payload={"related_to": "diagram"},
            element_id="diagram",
        )
        assert visual.ok and visual.rect is not None
        rect: Rect = visual.rect
        elements.append(
            {
                "type": "draw_shape",
                "payload": {
                    "shape": "circle",
                    "position": {"x": rect.x, "y": rect.y},
                    "size": {"w": rect.w, "h": rect.h},
                    "color": "#00D9FF",
                    "stroke_width": 2.0,
                    "coordinate_space": "world",
                },
            }
        )

        closing = manager.place_payload(
            {
                "text": "So when the force grows, the acceleration grows with it "
                "for the same mass.",
                "style": "body",
            },
            kind="write_text",
        )
        closing["coordinate_space"] = "world"
        elements.append({"type": "write_text", "payload": closing})

        return {
            "viewport": {
                "width": width,
                "height": height,
                "profile": profile.name,
            },
            "avatar_exclusion": {
                "x": exclusion[0],
                "y": exclusion[1],
                "w": exclusion[2],
                "h": exclusion[3],
            },
            "elements": elements,
        }
    finally:
        layout.current_layout_profile.reset(token)
        layout.current_exclusion_rect.reset(token_ex)


def main() -> None:
    document = {
        "description": "Backend world placement per responsive profile.",
        "viewports": [build_viewport(w, h) for w, h in VIEWPORTS],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(document, indent=2) + "\n")
    print(f"wrote {OUTPUT} ({len(document['viewports'])} viewports)")


if __name__ == "__main__":
    main()
