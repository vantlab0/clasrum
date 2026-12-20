"""Continuous world-coordinate model for the infinite horizontal blackboard.

The teaching surface is **one** continuous horizontal world:

* ``x`` is non-negative and unbounded to the right (world units),
* ``y`` is restricted to ``[0, 1]`` (the fixed vertical content area),
* one world unit equals the board viewport **height**, so the same unit is
  used on every device and x/y are never scaled independently.

Legacy lessons were stored page-locally (``x``/``w`` normalized to the
viewport *width*, ``y``/``h`` to its *height*) with a ``page_index``.  They are
projected deterministically into the world exactly once at read time:

    world_x = (page_origin + local_x) * LEGACY_ASPECT
    world_w = local_w * LEGACY_ASPECT
    world_y = local_y
    world_h = local_h

``LEGACY_ASPECT`` is the reference aspect ratio of the old viewport.  Under it
the migrated content looks exactly as it did before; on any other device the
world simply shows more or less horizontally.  Page transitions are kept in
the event log (historical migrations are never removed) but they no longer
create separate visible pages: every workspace is composed on the one axis.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

#: Reference viewport aspect (width / height) assumed for legacy documents.
#: Mirrored by ``BoardWorldLayout.legacyAspect`` in Flutter.
LEGACY_ASPECT = 16.0 / 9.0

#: Payload marker written by the world-aware engine.  Elements carrying it are
#: already in world coordinates and are never re-projected.
WORLD_SPACE_KEY = "coordinate_space"
WORLD_SPACE_VALUE = "world"

#: Smallest allowed vertical/horizontal size of a board element.
MIN_WORLD_WIDTH = 0.05
MIN_WORLD_HEIGHT = 0.025

#: Upper bounds: an element may be wider than one viewport (a wide table or a
#: labelled diagram) but never taller than the board height.
MAX_WORLD_WIDTH = 4.0
MAX_WORLD_HEIGHT = 0.94


def is_world_element(element: Mapping[str, Any]) -> bool:
    """True when *element* already stores world coordinates."""
    if element.get("world_space") is True:
        return True
    payload = element.get("payload")
    if isinstance(payload, Mapping):
        if payload.get(WORLD_SPACE_KEY) == WORLD_SPACE_VALUE:
            return True
        if payload.get("world_space") is True:
            return True
        if isinstance(payload.get("world_position"), Mapping):
            return True
        if payload.get("world_x") is not None and payload.get("world_y") is not None:
            return True
    return False


def _float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def clamp_world_y(y: float, h: float) -> float:
    """Clamp a top edge so ``[y, y+h]`` stays inside the fixed vertical area."""
    h = max(MIN_WORLD_HEIGHT, min(h, MAX_WORLD_HEIGHT))
    return round(min(max(0.0, y), max(0.0, 1.0 - h)), 4)


def clamp_world_width(w: float) -> float:
    return round(max(MIN_WORLD_WIDTH, min(w, MAX_WORLD_WIDTH)), 4)


def clamp_world_height(h: float) -> float:
    return round(max(MIN_WORLD_HEIGHT, min(h, MAX_WORLD_HEIGHT)), 4)


def _element_page_index(element: Mapping[str, Any]) -> int:
    raw = element.get("page_index")
    if raw is None:
        payload = element.get("payload")
        if isinstance(payload, Mapping):
            raw = payload.get("page_index")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def persisted_world_origins(document: Mapping[str, Any] | None) -> dict[int, float]:
    """Legacy workspace origins persisted with a document (page-width units)."""
    origins: dict[int, float] = {0: 0.0}
    if not document:
        return origins
    for page in document.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        try:
            index = int(page.get("page_index"))
            origin = float(page.get("world_origin_x"))
        except (TypeError, ValueError):
            continue
        if index >= 0 and math.isfinite(origin):
            origins[index] = origin
    world = document.get("world")
    if isinstance(world, Mapping) and isinstance(world.get("origins"), Mapping):
        for key, value in world["origins"].items():
            try:
                index = int(key)
                origin = float(value)
            except (TypeError, ValueError):
                continue
            if index >= 0 and math.isfinite(origin):
                origins[index] = origin
    return origins


def _element_local_right(element: Mapping[str, Any]) -> float:
    position = element.get("position")
    size = element.get("size")
    x = _float(position.get("x")) if isinstance(position, Mapping) else 0.0
    w = _float(size.get("w")) if isinstance(size, Mapping) else 0.0
    if w <= 0:
        payload = element.get("payload")
        if isinstance(payload, Mapping):
            points = payload.get("points")
            if isinstance(points, list) and points:
                xs = [_float(p.get("x")) for p in points if isinstance(p, Mapping)]
                if xs:
                    w = max(xs) - min(min(xs), x)
    return x + max(w, 0.05)


def legacy_world_origins(document: Mapping[str, Any] | None) -> dict[int, float]:
    """World origin (world units) of every legacy workspace.

    Persisted origins win.  Workspaces that predate world coordinates are
    packed from the content they actually hold, so a text-only workspace
    advances by its text width instead of a fixed page grid.  Origins are
    monotonic: migrated workspaces can never overlap.
    """
    persisted = persisted_world_origins(document)
    by_page: dict[int, list[Mapping[str, Any]]] = {}
    max_page = 0
    for element in (document or {}).get("elements", []) or []:
        if not isinstance(element, Mapping):
            continue
        if element.get("removed_at_sequence") is not None:
            continue
        if is_world_element(element):
            continue
        page = _element_page_index(element)
        by_page.setdefault(page, []).append(element)
        max_page = max(max_page, page)
    if persisted:
        max_page = max(max_page, max(persisted))

    origins: dict[int, float] = {}
    cursor = 0.0
    for page in range(max_page + 1):
        persisted_origin = persisted.get(page)
        origin = cursor if persisted_origin is None else max(cursor, persisted_origin)
        origins[page] = round(origin * LEGACY_ASPECT, 4)
        next_persisted = persisted.get(page + 1)
        if next_persisted is not None:
            cursor = max(cursor, next_persisted)
            continue
        right = 0.0
        has_content = False
        for element in by_page.get(page, []):
            right = max(right, _element_local_right(element))
            has_content = True
        advance = 0.30 if not has_content else min(1.0, max(0.30, right + 0.04))
        cursor = origin + advance + 0.02
    return origins


def project_element(
    element: Mapping[str, Any],
    origins: Mapping[int, float],
) -> dict[str, Any]:
    """Return a world-coordinate copy of one element (never mutates input)."""
    projected = {
        **element,
        "payload": dict(element.get("payload") or {})
        if isinstance(element.get("payload"), Mapping)
        else element.get("payload"),
        "annotations": list(element.get("annotations") or []),
    }
    if is_world_element(element):
        projected["world_space"] = True
        position = element.get("position")
        size = element.get("size")
        if isinstance(position, Mapping):
            projected["position"] = {
                "x": round(max(0.0, _float(position.get("x"))), 4),
                "y": clamp_world_y(
                    _float(position.get("y")),
                    _float(size.get("h"), MIN_WORLD_HEIGHT)
                    if isinstance(size, Mapping)
                    else MIN_WORLD_HEIGHT,
                ),
            }
        return projected

    origin = float(origins.get(_element_page_index(element), 0.0))
    position = element.get("position") if isinstance(element.get("position"), Mapping) else {}
    size = element.get("size") if isinstance(element.get("size"), Mapping) else {}
    local_x = _float(position.get("x"))
    local_y = _float(position.get("y"))
    local_w = _float(size.get("w"), 0.18)
    local_h = _float(size.get("h"), 0.08)

    # Legacy content that was stacked below the first screen (mobile reading
    # reflow) is folded into the next horizontal column instead of being lost.
    overflow = math.floor(max(0.0, local_y + local_h - 1.0) + 1e-9)
    if overflow > 0:
        local_y = max(0.0, local_y - overflow)
        local_x += overflow

    world_x = round(max(0.0, (origin / LEGACY_ASPECT + local_x) * LEGACY_ASPECT), 4)
    world_w = clamp_world_width(local_w * LEGACY_ASPECT)
    world_h = clamp_world_height(min(local_h, 1.0))
    world_y = clamp_world_y(local_y, world_h)
    projected["position"] = {"x": world_x, "y": world_y}
    projected["size"] = {"w": world_w, "h": world_h}
    projected["world_space"] = True
    projected["legacy_position"] = {
        "x": _float(position.get("x")),
        "y": _float(position.get("y")),
    }
    projected["legacy_size"] = {
        "w": _float(size.get("w")),
        "h": _float(size.get("h")),
    }
    return projected


def project_document(document: Mapping[str, Any] | None) -> dict[str, Any]:
    """World-coordinate projection of a whole board document.

    The returned document keeps the original ``pages``/``active_page`` fields
    for legacy replay compatibility but every element carries world
    ``position``/``size``.  Idempotent: projecting twice is a no-op.
    """
    base = dict(document or {})
    origins = legacy_world_origins(base)
    elements = [
        project_element(element, origins)
        for element in (base.get("elements") or [])
        if isinstance(element, Mapping)
    ]
    base["elements"] = elements
    base["world_origins"] = {str(key): value for key, value in origins.items()}
    base["world_model"] = 2
    base["legacy_aspect"] = LEGACY_ASPECT
    return base


def element_world_rect(element: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    """World-space ``(x, y, w, h)`` for an element, if it has geometry."""
    position = element.get("position")
    size = element.get("size")
    if isinstance(position, Mapping):
        x = _float(position.get("x"))
        y = _float(position.get("y"))
        w = _float(size.get("w")) if isinstance(size, Mapping) else 0.0
        h = _float(size.get("h")) if isinstance(size, Mapping) else 0.0
        if w > 0 or h > 0:
            return (x, y, max(w, 0.0), max(h, 0.0))
    payload = element.get("payload")
    if isinstance(payload, Mapping):
        points = payload.get("points")
        if isinstance(points, list) and points:
            xs = [_float(p.get("x")) for p in points if isinstance(p, Mapping)]
            ys = [_float(p.get("y")) for p in points if isinstance(p, Mapping)]
            if xs and ys:
                return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    return None


def world_right_edge(document: Mapping[str, Any] | None) -> float:
    """Right edge of every visible element in world coordinates."""
    projected = project_document(document)
    right = 0.0
    for element in projected.get("elements", []):
        if element.get("removed_at_sequence") is not None:
            continue
        rect = element_world_rect(element)
        if rect is None:
            continue
        right = max(right, rect[0] + rect[2])
    return round(right, 4)


__all__ = [
    "LEGACY_ASPECT",
    "MAX_WORLD_HEIGHT",
    "MAX_WORLD_WIDTH",
    "MIN_WORLD_HEIGHT",
    "MIN_WORLD_WIDTH",
    "WORLD_SPACE_KEY",
    "WORLD_SPACE_VALUE",
    "clamp_world_height",
    "clamp_world_width",
    "clamp_world_y",
    "element_world_rect",
    "is_world_element",
    "legacy_world_origins",
    "persisted_world_origins",
    "project_document",
    "project_element",
    "world_right_edge",
]
