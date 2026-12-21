"""Generate app/lib/dev/board_demo_data.g.dart from the real world layout.

Both the desktop and mobile-landscape fixtures come from the actual backend
layout engine, so the Playwright recordings reflect production placement
(region advance, gaps, wrapping) instead of hardcoded x/y values.

Run from backend/:
    .venv/bin/python scripts/generate_board_demo_fixture.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.board import layout  # noqa: E402
from app.board.layout import BlackboardLayoutManager, LayoutProfile  # noqa: E402

OUTPUT = REPO_DIR / "app" / "lib" / "dev" / "board_demo_data.g.dart"
VIEWPORTS = ((1440, 900, "Desktop"), (844, 390, "Mobile"))

SVG_FORCE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="250" y="250" width="220" height="140" rx="18" fill="none" stroke="#00D9FF" stroke-width="6"/>'
    '<line x1="470" y1="320" x2="690" y2="320" stroke="#FFD740" stroke-width="7"/>'
    '<polygon points="690,320 660,302 660,338" fill="#FFD740"/>'
    '<line x1="360" y1="250" x2="360" y2="110" stroke="#76FF03" stroke-width="7"/>'
    '<polygon points="360,110 342,140 378,140" fill="#76FF03"/>'
    '<line x1="360" y1="390" x2="360" y2="470" stroke="#FF6EC7" stroke-width="7"/>'
    '<polygon points="360,470 342,440 378,440" fill="#FF6EC7"/>'
    '</svg>'
)
SVG_SET = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<circle cx="200" cy="250" r="110" fill="none" stroke="#B388FF" stroke-width="6"/>'
    '<circle cx="600" cy="250" r="110" fill="none" stroke="#1DE9B6" stroke-width="6"/>'
    '<line x1="310" y1="250" x2="490" y2="250" stroke="#FFD740" stroke-width="6"/>'
    '<polygon points="490,250 462,234 462,266" fill="#FFD740"/>'
    '<polygon points="310,250 338,234 338,266" fill="#FFD740"/>'
    '</svg>'
)


def build_events(width: int, height: int) -> list[dict]:
    profile = LayoutProfile.from_viewport(width, height)
    token = layout.current_layout_profile.set(profile)
    try:
        manager = BlackboardLayoutManager({"elements": []})
        events: list[dict] = []
        sequence = 0

        def emit(event_type: str, element_id: str, payload: dict) -> None:
            nonlocal sequence
            sequence += 1
            payload = dict(payload)
            payload["coordinate_space"] = "world"
            events.append(
                {
                    "event_id": f"demo_{sequence}",
                    "session_id": "demo-session",
                    "sequence": sequence,
                    "type": event_type,
                    "element_id": element_id,
                    "payload": payload,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "board_revision": sequence,
                    "animate": True,
                }
            )

        def text(kind: str, value: str, style: str, element_id: str) -> None:
            placed = manager.place_payload(
                {"text": value, "style": style, "color": "primary"}, kind=kind
            )
            emit(kind, element_id, placed)

        def heading(value: str, element_id: str) -> None:
            placed = manager.place_payload(
                {"text": value, "level": 2, "style": "heading", "color": "blue",
                 "underline": True},
                kind="write_heading",
            )
            emit("write_heading", element_id, placed)

        def equation(value: str, element_id: str) -> None:
            placed = manager.place_payload(
                {"latex": value, "color": "yellow"}, kind="write_equation"
            )
            emit("write_equation", element_id, placed)

        def bullets(items: list[str], element_id: str) -> None:
            placed = manager.place_payload(
                {"items": items, "style": "bullet", "marker_color": "yellow"},
                kind="write_bullet_list",
            )
            emit("write_bullet_list", element_id, placed)

        def illustration(svg: str, title: str, element_id: str) -> None:
            placed = manager.place_element(
                "illustration", width=0.42, height=0.34,
                payload={"related_to": title}, element_id=element_id,
            )
            if not placed.ok or placed.rect is None:
                return
            rect = placed.rect
            emit(
                "svg_illustration",
                element_id,
                {
                    "svg": svg,
                    "view_box": "0 0 800 500",
                    "content_hash": f"demo_{element_id}",
                    "element_count": 8,
                    "title": title,
                    "alt": title,
                    "region": rect.as_payload(),
                    "position": {"x": rect.x, "y": rect.y},
                    "size": {"w": rect.w, "h": rect.h},
                },
            )

        heading("Newton's Second Law", "h1")
        text("write_text",
             "The net force on an object equals its mass times its acceleration. "
             "This one relationship connects pushes, pulls and the motion you can observe.",
             "body", "t1")
        equation(r"F = m\,a", "e1")
        bullets(["Force is a vector: direction matters", "Mass resists acceleration",
                 "Doubling the force doubles the acceleration"], "b1")
        illustration(SVG_FORCE, "force diagram", "v1")
        text("write_text",
             "Worked example: a 2 kg block under a 10 N net force accelerates at 5 m/s².",
             "body", "t2")
        equation(r"a = \frac{F}{m} = \frac{10}{2} = 5\ \mathrm{m/s^2}", "e2")

        heading("Why the board never ends", "h2")
        text("write_text",
             "Each column holds one readable idea. When it fills, the world opens a new "
             "region to the right instead of erasing or stacking over the old one.",
             "body", "t3")
        bullets(["No page boundaries", "No vertical scrolling",
                 "The camera follows the newest region"], "b2")
        equation(r"\text{world width} \to \infty", "e3")

        heading("Horizontal expansion", "h3")
        text("write_text",
             "Drag right to revisit earlier material while the tutor keeps writing.",
             "body", "t4")
        illustration(SVG_SET, "set diagram", "v2")
        bullets(["A ∪ B", "shared element x"], "b3")

        heading("One continuous surface", "h4")
        text("write_text",
             "Every region stays on the same axis: nothing is erased to make room.",
             "body", "t5")
        equation(r"x_1 < x_2 < x_3 < \dots", "e4")
        text("write_text",
             "Prepaid credits and membership allowances live in the same wallet, "
             "but every deduction keeps its source in the ledger.",
             "body", "t6")
        return events
    finally:
        layout.current_layout_profile.reset(token)


def main() -> None:
    chunks: list[str] = []
    for width, height, label in VIEWPORTS:
        events = build_events(width, height)
        payload = json.dumps(
            {"viewport": {"width": width, "height": height}, "events": events},
            ensure_ascii=False,
        )
        assert "'''" not in payload
        right = max(
            e["payload"]["position"]["x"] + e["payload"]["size"]["w"]
            for e in events if "size" in e["payload"]
        )
        name = f"boardDemo{label}Json"
        chunks.append(f"const String {name} = r'''\n{payload}\n''';\n")
        print(f"{label} {width}x{height}: {len(events)} events, world right {right:.2f}")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        "// GENERATED by backend/scripts/generate_board_demo_fixture.py -- do not edit.\n"
        "// Real backend world placement for the Playwright board recordings.\n"
        + "\n".join(chunks)
    )
    print(f"wrote {OUTPUT}")


if __name__ == "__main__":
    main()
