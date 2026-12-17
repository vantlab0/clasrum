"""Two-lane teaching layout + continuous world coordinates.

Written explanations belong to the left lane, diagrams and other visuals to the
right lane, and each lane grows independently. World origins are append-only:
legacy documents are migrated by packing their real content, new workspaces are
allocated to the right of existing content, and a workspace allocation never
clears history.
"""
from __future__ import annotations

from app.board.layout import (
    LANE_TEXT,
    LANE_VISUAL,
    BlackboardLayoutManager,
    LayoutNoSpaceError,
    Rect,
    lane_for,
    lane_rect,
    world_origin_for_new_workspace,
    world_origins,
    world_right_edge,
)
from app.board.service import apply_event_to_document, empty_document


def _write(manager: BlackboardLayoutManager, text: str, **kwargs):
    return manager.place_text({"text": text, "style": "body", **kwargs})


def _overlaps(a: Rect, b: Rect) -> bool:
    return a.intersects(b)


def test_text_keeps_the_left_lane() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    payload = _write(manager, "Newton's second law relates force, mass and acceleration.")
    rect = Rect(
        payload["position"]["x"],
        payload["position"]["y"],
        payload["size"]["w"],
        payload["size"]["h"],
    )
    assert rect.x == 0.04
    assert rect.x2 <= lane_rect(LANE_TEXT).x2 + 1e-6


def test_diagrams_keep_the_right_lane() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    result = manager.place_element("diagram", width=0.36, height=0.28)
    assert result.ok and result.rect is not None
    assert result.rect.x >= lane_rect(LANE_VISUAL).x - 1e-6
    assert result.rect.x2 <= lane_rect(LANE_VISUAL).x2 + 1e-6


def test_lane_classification_understands_element_types() -> None:
    assert lane_for("write_text") == LANE_TEXT
    assert lane_for("write_equation") == LANE_TEXT
    assert lane_for("write_table") == LANE_TEXT
    assert lane_for("draw_diagram") == LANE_VISUAL
    assert lane_for("svg_illustration") == LANE_VISUAL
    assert lane_for("create_coordinate_system") == LANE_VISUAL


def test_lanes_grow_independently() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    # Fill the text lane substantially.
    text_rects = []
    for index in range(6):
        payload = _write(manager, f"Step {index}: simplify the term.")
        text_rects.append(
            Rect(
                payload["position"]["x"],
                payload["position"]["y"],
                payload["size"]["w"],
                payload["size"]["h"],
            )
        )
    diagram = manager.place_element("diagram", width=0.36, height=0.24)
    assert diagram.ok and diagram.rect is not None
    # The diagram starts at the top of its own lane, not below the text.
    assert diagram.rect.y == 0.045
    assert diagram.rect.x >= lane_rect(LANE_VISUAL).x - 1e-6
    for text_rect in text_rects:
        assert not _overlaps(diagram.rect, text_rect)


def test_tall_diagram_does_not_push_text_down() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    diagram = manager.place_element("diagram", width=0.40, height=0.60)
    assert diagram.ok
    payload = _write(manager, "The diagram on the right shows the force vectors.")
    assert payload["position"]["y"] == 0.045


def test_long_equation_may_span_both_lanes() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    latex = r"\frac{-b \pm \sqrt{b^2 - 4ac}}{2a} = \frac{-b}{2a} \pm \frac{\sqrt{b^2-4ac}}{2a}"
    payload = manager.place_text({"latex": latex, "style": "equation"})
    assert payload["size"]["w"] > lane_rect(LANE_TEXT).w


def test_mixed_content_never_overlaps() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    placed: list[Rect] = []
    for index in range(6):
        payload = _write(manager, f"Line {index}.")
        placed.append(
            Rect(
                payload["position"]["x"],
                payload["position"]["y"],
                payload["size"]["w"],
                payload["size"]["h"],
            )
        )
        if index % 2 == 0:
            visual = manager.place_element("diagram", width=0.30, height=0.18)
            assert visual.ok and visual.rect is not None
            placed.append(visual.rect)
    for index, rect in enumerate(placed):
        for previous in placed[:index]:
            assert not _overlaps(rect, previous), (index, rect, previous)


def _text_event(sequence: int, element_id: str, x: float, width: float = 0.4) -> dict:
    return {
        "type": "write_text",
        "sequence": sequence,
        "element_id": element_id,
        "payload": {
            "text": f"line {element_id}",
            "position": {"x": x, "y": 0.1},
            "size": {"w": width, "h": 0.08},
        },
    }


def _transition_event(sequence: int, to_page: int, world_origin_x: float | None = None) -> dict:
    payload = {
        "scope": "all",
        "page_transition": True,
        "from_page": to_page - 1,
        "to_page": to_page,
        "page_id": f"page_{to_page}",
    }
    if world_origin_x is not None:
        payload["world_origin_x"] = world_origin_x
    return {"type": "clear", "sequence": sequence, "payload": payload}


def test_legacy_document_migrates_to_packed_world_origins() -> None:
    document = empty_document("lesson-world")
    document = apply_event_to_document(document, _text_event(1, "a", 0.04))
    document = apply_event_to_document(document, _transition_event(2, 1))
    document = apply_event_to_document(document, _text_event(3, "b", 0.04))
    origins = world_origins(document)
    assert origins[0] == 0.0
    assert origins[1] > 0.4
    # Older content is never removed by the workspace allocation.
    assert [e["element_id"] for e in document["elements"]] == ["a", "b"]
    assert document["active_page"] == 1


def test_persisted_world_origin_wins_over_migration() -> None:
    document = empty_document("lesson-world")
    document = apply_event_to_document(document, _text_event(1, "a", 0.04))
    document = apply_event_to_document(
        document, _transition_event(2, 1, world_origin_x=4.25)
    )
    assert world_origins(document)[1] == 4.25
    document = apply_event_to_document(document, _text_event(3, "b", 0.04))
    assert world_right_edge(document) >= 4.25


def test_new_workspace_origin_is_right_of_existing_content() -> None:
    document = empty_document("lesson-world")
    document = apply_event_to_document(document, _text_event(1, "a", 0.04, width=0.4))
    origin = world_origin_for_new_workspace(document)
    assert origin > world_right_edge(document)
    document = apply_event_to_document(
        document, _transition_event(2, 1, world_origin_x=origin)
    )
    # Origins only grow: the migrated cursor may sit slightly right of the
    # allocation hint, never left of it.
    assert world_origins(document)[1] >= origin


def test_world_origins_are_monotonic_for_many_workspaces() -> None:
    document = empty_document("lesson-world")
    sequence = 1
    for page in range(1, 6):
        origin = world_origin_for_new_workspace(document)
        document = apply_event_to_document(
            document, _transition_event(sequence, page, world_origin_x=origin)
        )
        sequence += 1
        document = apply_event_to_document(
            document, _text_event(sequence, f"e{page}", 0.04)
        )
        sequence += 1
    origins = world_origins(document)
    ordered = [origins[page] for page in sorted(origins)]
    assert ordered == sorted(ordered)
    assert len(set(ordered)) == len(ordered)


def test_workspace_allocation_is_idempotent_and_never_clears() -> None:
    document = empty_document("lesson-world")
    document = apply_event_to_document(document, _text_event(1, "a", 0.04))
    document = apply_event_to_document(
        document, _transition_event(2, 1, world_origin_x=1.2)
    )
    # A second allocation to the same page must not erase the earlier element.
    document = apply_event_to_document(
        document, _transition_event(3, 1, world_origin_x=1.2)
    )
    assert document["elements"][0]["removed_at_sequence"] is None
    assert document["world"]["origins"]["1"] == 1.2


def test_full_text_lane_fails_cleanly_for_workspace_allocation() -> None:
    manager = BlackboardLayoutManager({"elements": []})
    with_space = True
    index = 0
    while with_space:
        try:
            _write(manager, f"Line {index} occupies the left lane vertically.")
        except LayoutNoSpaceError:
            with_space = False
        index += 1
        assert index < 200
    # A fresh manager (new workspace) accepts content again.
    fresh = BlackboardLayoutManager({"elements": [], "active_page": 1})
    assert _write(fresh, "Fresh workspace line.")["position"]["y"] == 0.045
