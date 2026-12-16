"""Unified board object model (CONTRACTS §13).

One discriminated object type covers everything the board can hold:

* ``text`` / ``equation``       native Flutter rendering (WRITE)
* ``svg_illustration``         validated SVG (DRAW)
* ``annotation``               student-owned freehand ink

The model is deliberately *data only*: content schemas are closed unions with
``extra="forbid"`` so a model or client can never smuggle executable rendering
instructions (widget trees, JS, HTML, external URLs) into the board.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class BoardModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Bounds(BoardModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    w: float = Field(gt=0.0, le=1.0)
    h: float = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _inside_board(self) -> "Bounds":
        if self.x + self.w > 1.0001 or self.y + self.h > 1.0001:
            raise ValueError("bounds must fit inside the normalized board")
        return self


class AnimationSpec(BoardModel):
    mode: Literal["draw", "fade", "none"] = "fade"
    duration_ms: int = Field(default=600, ge=0, le=10000)


class TextContent(BoardModel):
    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=5000)
    text_style: Literal[
        "h1", "h2", "h3", "h4", "h5", "h6", "heading", "subheading", "body",
        "small", "definition", "definitionTerm", "bullet", "numbered", "label",
        "caption", "note", "code",
    ] = "body"
    alignment: Literal["left", "center", "right"] = "left"
    color: str | None = Field(default=None, max_length=32)


class EquationContent(BoardModel):
    kind: Literal["equation"] = "equation"
    latex: str = Field(min_length=1, max_length=1200)
    display: bool = True
    color: str | None = Field(default=None, max_length=32)

    @field_validator("latex")
    @classmethod
    def _no_markup(cls, value: str) -> str:
        if "<" in value or ">" in value:
            raise ValueError("equation latex must not contain angle brackets")
        return value


class SvgIllustrationContent(BoardModel):
    kind: Literal["svg_illustration"] = "svg_illustration"
    svg_content: str = Field(min_length=1)
    view_box: str = Field(default="0 0 800 500", max_length=64)
    content_hash: str = Field(min_length=8, max_length=64)
    title: str | None = Field(default=None, max_length=200)
    appearance: Literal["educational_freehand"] = "educational_freehand"


class AnnotationContent(BoardModel):
    kind: Literal["annotation"] = "annotation"
    points: list[tuple[float, float]] = Field(min_length=2, max_length=4000)
    color: str = Field(default="#FFFFFF", max_length=32)
    stroke_width: float = Field(default=2.0, gt=0, le=32)

    @field_validator("points")
    @classmethod
    def _normalized(cls, value: list[tuple[float, float]]) -> list[tuple[float, float]]:
        for x, y in value:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("annotation points must be normalized to [0,1]")
        return value


ObjectContent = Annotated[
    Union[TextContent, EquationContent, SvgIllustrationContent, AnnotationContent],
    Field(discriminator="kind"),
]

ObjectType = Literal["text", "equation", "svg_illustration", "annotation"]
Owner = Literal["ai", "student", "system"]
Visibility = Literal["visible", "hidden"]


class BoardObject(BoardModel):
    id: str = Field(min_length=1, max_length=64)
    page_id: str = Field(min_length=1, max_length=64)
    type: ObjectType
    owner: Owner
    source_event_id: str = Field(min_length=1, max_length=64)
    segment_id: str | None = Field(default=None, max_length=64)
    z_index: int = Field(default=0, ge=-100, le=10000)
    bounds: Bounds
    content: ObjectContent
    animation: AnimationSpec = Field(default_factory=AnimationSpec)
    revision: int = Field(default=1, ge=1)
    visibility: Visibility = "visible"

    @model_validator(mode="after")
    def _type_matches_content(self) -> "BoardObject":
        if self.type != self.content.kind:
            raise ValueError(
                f"object type {self.type!r} does not match content kind {self.content.kind!r}"
            )
        if self.type == "annotation" and self.owner == "ai":
            raise ValueError("annotations are student-owned; AI may never own ink annotations")
        return self


#: Object types that AI board management may erase/clear.  Student annotations
#: are deliberately excluded (they are never AI-owned).
AI_OWNED_OBJECT_TYPES: frozenset[str] = frozenset({"text", "equation", "svg_illustration"})
AI_MANAGEMENT_OPERATIONS: frozenset[str] = frozenset(
    {
        "erase_object",
        "clear_layer",
        "highlight_object",
        "move_object",
        "resize_object",
        "update_object",
        "create_page",
        "restore_snapshot",
        "set_visibility",
        "reorder_object",
    }
)


class BoardManagementOperation(BoardModel):
    """Deterministic backend-side board management (never a teaching tool)."""

    operation: Literal[
        "erase_object",
        "clear_layer",
        "highlight_object",
        "move_object",
        "resize_object",
        "update_object",
        "create_page",
        "restore_snapshot",
        "set_visibility",
        "reorder_object",
    ]
    lesson_id: str = Field(min_length=1, max_length=64)
    target_ids: list[str] = Field(default_factory=list, max_length=64)
    page_id: str | None = Field(default=None, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _never_touch_student_ink(self) -> "BoardManagementOperation":
        if self.operation in {"erase_object", "clear_layer"} and not self.target_ids and not self.page_id:
            raise ValueError("erase/clear requires explicit target ids or a page scope")
        return self


__all__ = [
    "AI_MANAGEMENT_OPERATIONS",
    "AI_OWNED_OBJECT_TYPES",
    "AnimationSpec",
    "AnnotationContent",
    "BoardManagementOperation",
    "BoardObject",
    "Bounds",
    "EquationContent",
    "ObjectContent",
    "ObjectType",
    "Owner",
    "SvgIllustrationContent",
    "TextContent",
    "Visibility",
]
