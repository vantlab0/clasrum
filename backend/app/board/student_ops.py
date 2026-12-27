"""Validated student blackboard operations.

The student never sends raw board events. The client sends one ``board.student_op``
message, the backend stamps ownership (``owner: student``), validates geometry and
targets, and appends ordinary board events through :class:`BoardService`.

Teacher content is protected structurally: erase/move targets are checked against
student ownership before anything is persisted, and student clears only remove
student-owned elements.
"""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

MAX_POINTS = 400
MAX_ERASE_TARGETS = 20
MAX_TEXT = 500
MAX_OP_ID = 64

WorldX = Annotated[float, Field(ge=0.0, le=10000.0, allow_inf_nan=False)]
WorldY = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
StrokeWidth = Annotated[float, Field(ge=0.5, le=8.0, allow_inf_nan=False)]


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    x: WorldX
    y: WorldY


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)

    op_id: str = Field(min_length=6, max_length=MAX_OP_ID, pattern=r"^[A-Za-z0-9_-]+$")
    color: str | None = Field(default=None, max_length=8)


class InkOp(_Op):
    op: Literal["ink"]
    tool: Literal["pen", "highlighter"]
    points: list[Point] = Field(min_length=2, max_length=MAX_POINTS)
    width: StrokeWidth = 2.0


class ShapeOp(_Op):
    op: Literal["shape"]
    shape: Literal["line", "rect", "ellipse", "arrow"]
    start: Point
    end: Point


class TextOp(_Op):
    op: Literal["text"]
    position: Point
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class EraseOp(_Op):
    op: Literal["erase"]
    element_ids: list[str] = Field(min_length=1, max_length=MAX_ERASE_TARGETS)


class MoveOp(_Op):
    op: Literal["move"]
    element_id: str = Field(min_length=1, max_length=64)
    position: Point


class ClearOp(_Op):
    op: Literal["clear"]


StudentOp = Annotated[
    Union[InkOp, ShapeOp, TextOp, EraseOp, MoveOp, ClearOp],
    Field(discriminator="op"),
]


class StudentOpEnvelope(RootModel[StudentOp]):
    """One student operation exactly as sent on the wire.

    The operation is a discriminated union keyed on its own ``op`` field, so
    the envelope must validate the operation object itself. Wrapping it in a
    model with an ``op`` field would make pydantic read the discriminator as
    the field value and expect ``{"op": {"op": ...}}``.
    """


def _clean_color(value: str | None, fallback: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return fallback
    if raw.startswith("#") and len(raw) == 7:
        try:
            int(raw[1:], 16)
            return raw.upper()
        except ValueError:
            return fallback
    return raw if raw.isalpha() else fallback


def ink_payload(op: InkOp) -> dict[str, Any]:
    points = [{"x": round(p.x, 4), "y": round(p.y, 4)} for p in op.points]
    xs = [p["x"] for p in points]
    ys = [p["y"] for p in points]
    return {
        "owner": "student",
        "coordinate_space": "world",
        "client_op_id": op.op_id,
        "points": points,
        "closed": False,
        "smooth": True,
        "color": _clean_color(op.color, "yellow" if op.tool == "highlighter" else "primary"),
        "stroke_width": op.width,
        "opacity": 0.35 if op.tool == "highlighter" else 1.0,
        "position": {"x": min(xs), "y": min(ys)},
        "size": {"w": max(max(xs) - min(xs), 0.01), "h": max(max(ys) - min(ys), 0.01)},
    }


def shape_event(op: ShapeOp) -> tuple[str, dict[str, Any]]:
    color = _clean_color(op.color, "cyan")
    start = {"x": round(op.start.x, 4), "y": round(op.start.y, 4)}
    end = {"x": round(op.end.x, 4), "y": round(op.end.y, 4)}
    base = {"owner": "student", "coordinate_space": "world", "client_op_id": op.op_id, "color": color}
    if op.shape == "line":
        return "draw_line", {**base, "start": start, "end": end, "stroke_width": 2.0}
    if op.shape == "arrow":
        return "draw_arrow", {**base, "start": start, "end": end, "stroke_width": 2.0}
    x, y = min(start["x"], end["x"]), min(start["y"], end["y"])
    w = max(abs(end["x"] - start["x"]), 0.02)
    h = max(abs(end["y"] - start["y"]), 0.02)
    return "draw_shape", {
        **base,
        "shape": "rect" if op.shape == "rect" else "ellipse",
        "position": {"x": round(x, 4), "y": round(y, 4)},
        "size": {"w": round(w, 4), "h": round(h, 4)},
        "stroke_width": 2.0,
    }


def text_payload(op: TextOp) -> dict[str, Any]:
    # Conservative one-line world box; the backend layout is not consulted for
    # student overlays (they are annotations, not teaching flow).
    width = min(3.0, max(0.18, len(op.text) * 0.02))
    return {
        "owner": "student",
        "coordinate_space": "world",
        "client_op_id": op.op_id,
        "text": op.text,
        "style": "body",
        "color": _clean_color(op.color, "primary"),
        "position": {"x": round(op.position.x, 4), "y": round(op.position.y, 4)},
        "size": {"w": round(width, 4), "h": 0.06},
    }


def is_student_owned(element: dict[str, Any]) -> bool:
    payload = element.get("payload") or {}
    return payload.get("owner") == "student" or element.get("owner") == "student"


def author_id_of(element: dict[str, Any]) -> str | None:
    payload = element.get("payload") or {}
    raw = payload.get("author_id") or element.get("author_id")
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def is_owned_by(element: dict[str, Any], author_id: str | None) -> bool:
    """True when *element* is a student annotation owned by *author_id*.

    Legacy student elements (no author_id) are treated as owned by the generic
    student role only when no explicit author_id is being enforced by a caller
    that passes None; callers enforcing a specific author should pass that
    author's id and will not match legacy anonymous elements.
    """
    if not is_student_owned(element):
        return False
    owner = author_id_of(element)
    if author_id is None:
        # No specific author context: any student-owned element qualifies.
        return True
    if owner is None:
        # Legacy anonymous student element: do not allow another participant to
        # claim/mutate it implicitly except explicit host moderation paths (none
        # here). Returning False is the safe default.
        return False
    return owner == str(author_id)


def finite_point(point: Point) -> bool:
    return math.isfinite(point.x) and math.isfinite(point.y)


__all__ = [
    "ClearOp",
    "EraseOp",
    "InkOp",
    "MoveOp",
    "ShapeOp",
    "StudentOp",
    "StudentOpEnvelope",
    "TextOp",
    "author_id_of",
    "ink_payload",
    "is_owned_by",
    "is_student_owned",
    "shape_event",
    "text_payload",
]
