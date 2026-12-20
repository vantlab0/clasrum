"""Strict DRAW request/result contracts (Qwen 3.7 Flash SVG authoring)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

VisualStyle = Literal["educational_freehand", "semi_realistic", "diagram"]
Complexity = Literal["simple", "medium", "detailed"]


class DrawingModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class DrawingRequest(DrawingModel):
    """One illustration request. No coordinates: placement is backend-owned."""

    drawing_id: str = Field(min_length=1, max_length=64)
    lesson_id: str = Field(min_length=1, max_length=64)
    concept: str = Field(min_length=1, max_length=200)
    drawing_instruction: str = Field(min_length=1, max_length=1400)
    visual_style: VisualStyle = "educational_freehand"
    complexity: Complexity = "medium"
    labels: list[str] = Field(default_factory=list, max_length=12)
    title: str | None = Field(default=None, max_length=160)
    output_format: Literal["svg"] = "svg"


class DrawingResult(DrawingModel):
    drawing_id: str
    svg_content: str = Field(min_length=1)
    view_box: str = Field(default="0 0 800 500", max_length=64)
    element_count: int = Field(default=0, ge=0)
    content_hash: str = Field(min_length=8, max_length=64)
    attempts: int = Field(default=1, ge=1)
    cached: bool = False


__all__ = [
    "Complexity",
    "DrawingRequest",
    "DrawingResult",
    "VisualStyle",
]
