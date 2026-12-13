"""Pydantic v2 argument models + OpenAI-style JSON Schemas for the tool registry.

Authority: ``docs/CONTRACTS.md`` §3 (board event payloads) and §4 (tool registry).

Design rules enforced here (all validation happens server-side, once):

* Every tool argument object is *closed* (``extra="forbid"`` -> JSON Schema
  ``additionalProperties: false``) and every field is bounded/typed.
* Numeric fields reject ``NaN``/``inf`` (``allow_inf_nan=False``) and carry
  explicit ``minimum``/``maximum`` in the emitted schema.
* Text is length-limited (<= 2000 chars), list lengths are capped, and colors
  are either a chalk palette role name or an explicit ``#RRGGBB`` string.
* :meth:`BoardArgsModel.build_payload` returns the *normalized* board-event
  payload: fully resolved defaults, rounded floats, no ``None`` values. The
  registry never passes raw model-derived dicts through.
* :func:`openai_tool_schema` produces the OpenAI function-tool schema sent to
  Qwen (``$ref`` inlined, ``title``/``default`` noise stripped, closed objects).

This module contains **no** I/O, no mutation and no side effects: it is pure
validation/normalisation. Board mutation lives in :mod:`app.board.service`.
"""
from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.board.palette import sanitize_illustration_color
from app.db.constants import CHALK_COLORS

# ---------------------------------------------------------------------------
# primitive building blocks
# ---------------------------------------------------------------------------

MAX_TEXT = 2000
MAX_SHORT_TEXT = 300
MAX_LABEL = 200
MAX_LATEX = 1200
MAX_ID = 64
MAX_EXPRESSION = 200
MAX_TITLE = 300
MAX_CAPTION = 300
MAX_NOTES = 500
MAX_ITEMS = 20
MAX_POINTS = 400
MAX_DIAGRAM_NODES = 20
MAX_DIAGRAM_EDGES = 40
MAX_DATA_POINTS = 50
MAX_DASH_SEGMENTS = 20

# Data-coordinate magnitude used by graph tools (not normalized canvas space).
DATA_COORD_LIMIT = 1_000_000.0

HEX_OR_ROLE_PATTERN = (
    r"^(#(?:[0-9a-fA-F]{6})|primary|secondary|blue|yellow|red|green)$"
)
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _normalize_color(value: str) -> str:
    value = value.strip()
    if value in CHALK_COLORS:
        return value
    if _HEX_RE.match(value):
        return "#" + value[1:].upper()
    raise ValueError(
        "color must be a chalk role name (primary, secondary, blue, yellow, red, "
        "green) or a #RRGGBB hex string"
    )


ColorStr = Annotated[
    str,
    StringConstraints(pattern=HEX_OR_ROLE_PATTERN),
    AfterValidator(_normalize_color),
]


def _sanitize_illustration(value: Any) -> str:
    return sanitize_illustration_color(value)


# Illustrations (diagrams, drawings, graphs, generated visuals) may never use
# black/gray/off-white/dark ink on the black board.  BeforeValidator runs ahead
# of the shape check, so an untrusted hex is snapped to the bright palette here
# instead of being rejected or passed through verbatim.
IllustrationColorStr = Annotated[
    str,
    BeforeValidator(_sanitize_illustration),
    Field(pattern=r"^#[0-9A-F]{6}$"),
]

Normalized = Annotated[
    float,
    Field(ge=0.0, le=1.0, allow_inf_nan=False),
]
PositiveNormalized = Annotated[
    float,
    Field(gt=0.0, le=1.0, allow_inf_nan=False),
]
StrokeWidth = Annotated[float, Field(ge=0.5, le=4.0, allow_inf_nan=False)]
FontScale = Annotated[float, Field(ge=0.5, le=2.5, allow_inf_nan=False)]
Curve = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
DataCoord = Annotated[
    float, Field(ge=-DATA_COORD_LIMIT, le=DATA_COORD_LIMIT, allow_inf_nan=False)
]
Text2000 = Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]
ShortText = Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)]


# Board write text: bounded but NOT silently truncated. The model may write
# headings, paragraphs, definitions, lists, or LaTeX in one call.
MAX_BOARD_WRITE_CHARS = 5000


def _normalize_board_write_text(value: Any) -> str:
    """Normalize line endings and trim outer whitespace without truncating content."""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    # Collapse only excessive blank-line runs; preserve intentional structure.
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


BoardWriteText = Annotated[
    str,
    BeforeValidator(_normalize_board_write_text),
    Field(min_length=1, max_length=MAX_BOARD_WRITE_CHARS),
]

# Backward-compat aliases (older code/tests may import these names).
MAX_BOARD_LINE_WORDS = MAX_BOARD_WRITE_CHARS
MAX_BOARD_LINE_CHARS = MAX_BOARD_WRITE_CHARS


def _to_single_board_line(value: Any) -> str:
    return _normalize_board_write_text(value)


BoardLineText = BoardWriteText
LabelText = Annotated[str, Field(min_length=1, max_length=MAX_LABEL)]
IdText = Annotated[str, Field(min_length=1, max_length=MAX_ID)]

TextStyle = Literal[
    "body", "heading", "subheading", "definition", "label", "caption", "note", "code"
]
BulletStyle = Literal["bullet", "numbered"]
ShapeKind = Literal[
    "rect", "circle", "ellipse", "triangle", "polygon", "rhombus", "cylinder"
]
DiagramKind = Literal[
    "flowchart", "circuit", "force", "biology", "concept_map", "geometry", "generic"
]
HighlightStyle = Literal["underline", "circle", "box", "strike", "arrow", "reveal"]
EquationHighlightStyle = Literal["box", "underline"]
LineStyle = Literal["solid", "dashed"]


def _r(value: float) -> float:
    """Round normalized floats to 4 decimals so stored payloads stay compact."""
    rounded = round(float(value), 4)
    return 0.0 if rounded == 0 else rounded


def _clean(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values (optional fields are omitted, never null)."""
    return {key: value for key, value in payload.items() if value is not None}


class StrictModel(BaseModel):
    """Closed, finite-number argument model base class."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        frozen=True,
        str_strip_whitespace=True,
        validate_default=True,
    )


# ---------------------------------------------------------------------------
# geometry helpers
# ---------------------------------------------------------------------------


class Position(StrictModel):
    """Normalized top-left corner of an element's bounding box."""

    x: Normalized = Field(description="Normalized x in [0,1], origin at left edge.")
    y: Normalized = Field(description="Normalized y in [0,1], origin at top edge.")

    def to_payload(self) -> dict[str, float]:
        return {"x": _r(self.x), "y": _r(self.y)}


class Size(StrictModel):
    """Normalized element width/height (fractions of the board content rect)."""

    w: PositiveNormalized = Field(description="Normalized width in (0,1].")
    h: PositiveNormalized = Field(description="Normalized height in (0,1].")

    def to_payload(self) -> dict[str, float]:
        return {"w": _r(self.w), "h": _r(self.h)}


class Delta(StrictModel):
    """Normalized translation, each component in [-1,1]."""

    dx: Curve = Field(description="Horizontal delta in [-1,1].")
    dy: Curve = Field(description="Vertical delta in [-1,1].")

    def to_payload(self) -> dict[str, float]:
        return {"dx": _r(self.dx), "dy": _r(self.dy)}


class Region(StrictModel):
    """Normalized rectangular region (used by ``erase`` with scope=region)."""

    x: Normalized = Field(description="Region left edge, 0..1.")
    y: Normalized = Field(description="Region top edge, 0..1.")
    w: PositiveNormalized = Field(description="Region width, (0,1].")
    h: PositiveNormalized = Field(description="Region height, (0,1].")

    @model_validator(mode="after")
    def _inside_board(self) -> "Region":
        if self.x + self.w > 1.0 + 1e-9 or self.y + self.h > 1.0 + 1e-9:
            raise ValueError("region must lie inside the board (x+w <= 1, y+h <= 1)")
        return self

    def to_payload(self) -> dict[str, float]:
        return {"x": _r(self.x), "y": _r(self.y), "w": _r(self.w), "h": _r(self.h)}


class DataRange(StrictModel):
    """Two-element ``[min, max]`` range in data coordinates."""


RangeTuple = Annotated[
    list[DataCoord],
    Field(min_length=2, max_length=2, description="[min, max] with min < max."),
]


def _validate_range(name: str, values: list[float]) -> list[float]:
    if len(values) != 2:
        raise ValueError(f"{name} must have exactly two values [min, max]")
    low, high = float(values[0]), float(values[1])
    if not (math.isfinite(low) and math.isfinite(high)):
        raise ValueError(f"{name} values must be finite")
    if low >= high:
        raise ValueError(f"{name} requires min < max")
    if high - low < 1e-6:
        raise ValueError(f"{name} span is too small")
    return [low, high]


class DataPoint(StrictModel):
    """A point in data coordinates (graph layer), optionally labelled."""

    x: DataCoord = Field(description="Data-space x coordinate.")
    y: DataCoord = Field(description="Data-space y coordinate.")
    label: LabelText | None = Field(default=None, description="Optional point label.")
    color: IllustrationColorStr | None = Field(
        default=None, description="Bright illustration role or hex (sanitized)."
    )
    radius: Annotated[float, Field(ge=0.001, le=0.1, allow_inf_nan=False)] | None = Field(
        default=None, description="Marker radius as a fraction of the board (0.001..0.1)."
    )

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"x": _r(self.x), "y": _r(self.y)}
        if self.label is not None:
            payload["label"] = self.label
        if self.color is not None:
            payload["color"] = self.color
        if self.radius is not None:
            payload["radius"] = _r(self.radius)
        return payload


class CanvasPoint(StrictModel):
    """A point in normalized canvas coordinates."""

    x: Normalized
    y: Normalized

    def to_payload(self) -> dict[str, float]:
        return {"x": _r(self.x), "y": _r(self.y)}


# ---------------------------------------------------------------------------
# board tool arguments: text (layer 2)
# ---------------------------------------------------------------------------


class WriteTextArgs(StrictModel):
    """``board_write_text`` -> ``write_text`` (layer 2)."""

    text: Text2000 = Field(description="Text to write on the board (<=2000 chars).")
    style: TextStyle = Field(
        default="body",
        description="Text style; use heading/subheading for structure, code for code.",
    )
    position: Position = Field(description="Top-left position, normalized 0..1.")
    size: Size | None = Field(default=None, description="Optional explicit box size.")
    color: ColorStr | None = Field(default=None, description="Chalk role or hex color.")
    align: Literal["left", "center", "right"] | None = Field(
        default=None, description="Horizontal alignment inside the box."
    )
    font_scale: FontScale | None = Field(
        default=None, description="Relative font scale (0.5..2.5)."
    )
    max_width: PositiveNormalized | None = Field(
        default=None, description="Optional wrap width as a fraction of the board."
    )

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "text": self.text,
                "style": self.style,
                "position": self.position.to_payload(),
                "size": self.size.to_payload() if self.size else None,
                "color": self.color or "primary",
                "align": self.align or "left",
                "font_scale": _r(self.font_scale) if self.font_scale is not None else None,
                "max_width": _r(self.max_width) if self.max_width is not None else None,
            }
        )


class WriteHeadingArgs(StrictModel):
    """``board_write_heading`` -> ``write_heading`` (layer 2)."""

    text: Annotated[str, Field(min_length=1, max_length=400)] = Field(
        description="Heading text (<=400 chars)."
    )
    position: Position
    level: Literal[1, 2] = Field(
        default=2, description="1 (legacy) and 2 both render as H2; use 2."
    )
    color: ColorStr | None = Field(default=None)
    underline: bool = Field(default=True)

    def build_payload(self) -> dict[str, Any]:
        # H1 was too large. Level 1 is accepted for old callers but rendered at
        # the calmer H2 size instead.
        return _clean(
            {
                "text": self.text,
                "position": self.position.to_payload(),
                "level": 2,
                "color": self.color or "blue",
                "underline": self.underline,
            }
        )


class WriteDefinitionArgs(StrictModel):
    """``board_write_definition`` -> ``write_definition`` (layer 2)."""

    term: Annotated[str, Field(min_length=1, max_length=400)] = Field(
        description="The concept being defined."
    )
    text: Text2000 = Field(description="Definition body (<=2000 chars).")
    position: Position
    color: ColorStr | None = Field(default=None)
    term_style: Literal["chalk_blue"] = Field(
        default="chalk_blue",
        description="Presentation reserved for defined terms; only chalk_blue is valid.",
    )

    def build_payload(self) -> dict[str, Any]:
        return {
            "term": self.term,
            "text": self.text,
            "position": self.position.to_payload(),
            "color": self.color or "primary",
            "term_style": self.term_style,
        }


class WriteBulletListArgs(StrictModel):
    """``board_write_bullet_list`` -> ``write_bullet_list`` (layer 2)."""

    items: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)]],
        Field(min_length=1, max_length=MAX_ITEMS),
    ] = Field(description=f"1..{MAX_ITEMS} bullet items, each <=300 chars.")
    position: Position
    style: BulletStyle = Field(default="bullet")
    color: ColorStr | None = Field(default=None)
    marker_color: ColorStr | None = Field(default=None)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "items": list(self.items),
                "position": self.position.to_payload(),
                "style": self.style,
                "color": self.color or "primary",
                "marker_color": self.marker_color,
            }
        )


class UpdateTextArgs(StrictModel):
    """``board_update_text`` -> ``update_text``; requires an existing element id."""

    element_id: IdText = Field(description="Id of an existing text element to replace.")
    text: Text2000 | None = Field(default=None, description="New full text.")
    style: TextStyle | None = Field(default=None)
    color: ColorStr | None = Field(default=None)
    position: Position | None = Field(default=None)

    @model_validator(mode="after")
    def _at_least_one_change(self) -> "UpdateTextArgs":
        if self.text is None and self.style is None and self.color is None and self.position is None:
            raise ValueError("update_text requires at least one of text/style/color/position")
        return self

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "text": self.text,
                "style": self.style,
                "color": self.color,
                "position": self.position.to_payload() if self.position else None,
            }
        )


# ---------------------------------------------------------------------------
# board tool arguments: equations (layer 3)
# ---------------------------------------------------------------------------


class WriteEquationArgs(StrictModel):
    """``board_write_equation`` -> ``write_equation`` (layer 3)."""

    latex: Annotated[str, Field(min_length=1, max_length=MAX_LATEX)] = Field(
        description="LaTeX source rendered by the client (no markdown fences)."
    )
    position: Position
    size: Size | None = Field(default=None)
    color: ColorStr | None = Field(default=None)
    font_scale: FontScale | None = Field(default=None)
    caption: Annotated[str, Field(min_length=1, max_length=MAX_CAPTION)] | None = Field(
        default=None
    )

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "latex": self.latex,
                "position": self.position.to_payload(),
                "size": self.size.to_payload() if self.size else None,
                "color": self.color or "primary",
                "font_scale": _r(self.font_scale) if self.font_scale is not None else None,
                "caption": self.caption,
            }
        )


class UpdateEquationArgs(StrictModel):
    """``board_update_equation`` -> ``update_equation``; target must be an equation."""

    element_id: IdText = Field(description="Existing equation element id.")
    latex: Annotated[str, Field(min_length=1, max_length=MAX_LATEX)] = Field(
        description="Replacement LaTeX for the whole equation."
    )
    color: ColorStr | None = Field(default=None)
    font_scale: FontScale | None = Field(default=None)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "latex": self.latex,
                "color": self.color,
                "font_scale": _r(self.font_scale) if self.font_scale is not None else None,
            }
        )


class HighlightEquationArgs(StrictModel):
    """``board_highlight_equation`` -> ``highlight_equation``; target must be equation."""

    element_id: IdText = Field(description="Existing equation element id.")
    color: ColorStr | None = Field(default=None)
    style: EquationHighlightStyle = Field(default="box")

    def build_payload(self) -> dict[str, Any]:
        return {"color": self.color or "yellow", "style": self.style}


# ---------------------------------------------------------------------------
# board tool arguments: drawings (layer 4)
# ---------------------------------------------------------------------------


class DrawLineArgs(StrictModel):
    """``board_draw_line`` -> ``draw_line`` (layer 4)."""

    start: CanvasPoint = Field(description="Normalized start point, 0..1.")
    end: CanvasPoint = Field(description="Normalized end point, 0..1.")
    color: IllustrationColorStr | None = Field(default=None)
    stroke_width: StrokeWidth = Field(default=2.0)
    dash: Annotated[
        list[Annotated[float, Field(ge=0.5, le=50.0, allow_inf_nan=False)]],
        Field(min_length=1, max_length=MAX_DASH_SEGMENTS),
    ] | None = Field(default=None, description="Dash pattern lengths (logical px).")
    arrowhead: bool = Field(default=False)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "start": self.start.to_payload(),
                "end": self.end.to_payload(),
                "color": self.color or "#00D9FF",
                "stroke_width": _r(self.stroke_width),
                "dash": [_r(v) for v in self.dash] if self.dash else None,
                "arrowhead": self.arrowhead,
            }
        )


class DrawShapeArgs(StrictModel):
    """``board_draw_shape`` -> ``draw_shape`` (layer 4)."""

    shape: ShapeKind = Field(description="Shape primitive to draw.")
    position: Position = Field(description="Top-left of the shape's bounding box.")
    size: Size = Field(description="Bounding box size.")
    color: IllustrationColorStr | None = Field(default=None)
    fill_color: IllustrationColorStr | None = Field(default=None)
    stroke_width: StrokeWidth = Field(default=2.0)
    corners: Annotated[float, Field(ge=0.0, le=0.5, allow_inf_nan=False)] | None = Field(
        default=None, description="Corner rounding for rect shapes (0..0.5)."
    )
    points: Annotated[
        list[CanvasPoint], Field(min_length=3, max_length=200)
    ] | None = Field(default=None, description="Vertices, required for shape=polygon.")

    @model_validator(mode="after")
    def _polygon_needs_points(self) -> "DrawShapeArgs":
        if self.shape == "polygon" and not self.points:
            raise ValueError("draw_shape with shape=polygon requires points (3..200)")
        if self.shape != "polygon" and self.points:
            raise ValueError("points are only valid when shape=polygon")
        return self

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "shape": self.shape,
                "position": self.position.to_payload(),
                "size": self.size.to_payload(),
                "color": self.color or "#00D9FF",
                "fill_color": self.fill_color,
                "stroke_width": _r(self.stroke_width),
                "corners": _r(self.corners) if self.corners is not None else None,
                "points": [p.to_payload() for p in self.points] if self.points else None,
            }
        )


class DrawPathArgs(StrictModel):
    """``board_draw_path`` -> ``draw_path`` (layer 4)."""

    points: Annotated[list[CanvasPoint], Field(min_length=2, max_length=MAX_POINTS)] = Field(
        description=f"2..{MAX_POINTS} normalized points describing the path."
    )
    closed: bool = Field(default=False)
    smooth: bool = Field(default=True)
    color: IllustrationColorStr | None = Field(default=None)
    stroke_width: StrokeWidth = Field(default=2.0)
    fill_color: IllustrationColorStr | None = Field(default=None)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "points": [p.to_payload() for p in self.points],
                "closed": self.closed,
                "smooth": self.smooth,
                "color": self.color or "#00D9FF",
                "stroke_width": _r(self.stroke_width),
                "fill_color": self.fill_color,
            }
        )


class DrawArrowArgs(StrictModel):
    """``board_draw_arrow`` -> ``draw_arrow`` (layer 4)."""

    start: CanvasPoint
    end: CanvasPoint
    curve: Curve = Field(default=0.0, description="Curvature -1..1 (0 = straight).")
    label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)] | None = Field(
        default=None
    )
    color: IllustrationColorStr | None = Field(default=None)
    stroke_width: StrokeWidth = Field(default=2.0)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "start": self.start.to_payload(),
                "end": self.end.to_payload(),
                "curve": _r(self.curve),
                "label": self.label,
                "color": self.color or "#00D9FF",
                "stroke_width": _r(self.stroke_width),
            }
        )


class DiagramNode(StrictModel):
    """A node of a ``draw_diagram`` element."""

    id: IdText = Field(description="Stable node id referenced by edges.")
    label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)] | None = Field(
        default=None
    )
    shape: ShapeKind | None = Field(default="rect")
    position: Position
    size: Size | None = Field(default=None)
    color: IllustrationColorStr | None = Field(default=None)

    def to_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "id": self.id,
                "label": self.label,
                "shape": self.shape,
                "position": self.position.to_payload(),
                "size": self.size.to_payload() if self.size else None,
                "color": self.color,
            }
        )


class DiagramEdge(StrictModel):
    """An edge of a ``draw_diagram`` element."""

    source: IdText = Field(alias="from", description="Source node id.")
    target: IdText = Field(alias="to", description="Target node id.")
    label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)] | None = Field(
        default=None
    )
    style: Literal["solid", "dashed", "arrow"] = Field(default="solid")
    arrow: bool = Field(default=True)
    curve: Curve = Field(default=0.0)
    color: IllustrationColorStr | None = Field(
        default=None, description="Connector colour; defaults to a bright palette role."
    )

    def to_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "from": self.source,
                "to": self.target,
                "label": self.label,
                "style": self.style,
                "arrow": self.arrow,
                "curve": _r(self.curve),
                "color": self.color,
            }
        )


class DrawDiagramArgs(StrictModel):
    """``board_draw_diagram`` -> ``draw_diagram`` (layer 4)."""

    kind: DiagramKind = Field(description="Semantic diagram family.")
    nodes: Annotated[
        list[DiagramNode], Field(min_length=1, max_length=MAX_DIAGRAM_NODES)
    ] = Field(description=f"1..{MAX_DIAGRAM_NODES} nodes, unique ids, positions 0..1.")
    edges: Annotated[
        list[DiagramEdge], Field(max_length=MAX_DIAGRAM_EDGES)
    ] = Field(default_factory=list, description=f"0..{MAX_DIAGRAM_EDGES} edges.")
    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)] | None = Field(
        default=None
    )
    coordinate_note: Annotated[str, Field(min_length=1, max_length=MAX_NOTES)] | None = (
        Field(default=None, description="Optional coordinate-system note for the diagram.")
    )
    color: IllustrationColorStr | None = Field(
        default=None, description="Connector colour; nodes may override with their own."
    )

    @model_validator(mode="after")
    def _edges_reference_nodes(self) -> "DrawDiagramArgs":
        ids = [node.id for node in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("diagram node ids must be unique")
        id_set = set(ids)
        for edge in self.edges:
            if edge.source not in id_set:
                raise ValueError(f"edge.from references unknown node id {edge.source!r}")
            if edge.target not in id_set:
                raise ValueError(f"edge.to references unknown node id {edge.target!r}")
            if edge.source == edge.target:
                raise ValueError("diagram edges must connect two different nodes")
        return self

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "kind": self.kind,
                "nodes": [node.to_payload() for node in self.nodes],
                "edges": [edge.to_payload() for edge in self.edges],
                "title": self.title,
                "coordinate_note": self.coordinate_note,
                "color": self.color or "#2979FF",
            }
        )


# ---------------------------------------------------------------------------
# board tool arguments: graphs (layer 5)
# ---------------------------------------------------------------------------


class CreateCoordinateSystemArgs(StrictModel):
    """``board_create_coordinate_system`` -> ``create_coordinate_system`` (layer 5)."""

    position: Position = Field(description="Top-left of the plotting area, normalized.")
    size: Size = Field(description="Plot area size, normalized.")
    x_range: RangeTuple = Field(description="X axis data range [min, max].")
    y_range: RangeTuple = Field(description="Y axis data range [min, max].")
    grid: bool = Field(default=True)
    x_label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)] | None = Field(
        default=None
    )
    y_label: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)] | None = Field(
        default=None
    )
    x_step: Annotated[float, Field(gt=0.0, le=DATA_COORD_LIMIT, allow_inf_nan=False)] | None = (
        Field(default=None, description="Grid/axis tick spacing on x (data units).")
    )
    y_step: Annotated[float, Field(gt=0.0, le=DATA_COORD_LIMIT, allow_inf_nan=False)] | None = (
        Field(default=None)
    )
    color: IllustrationColorStr | None = Field(default=None)

    @field_validator("x_range", "y_range")
    @classmethod
    def _range_ok(cls, value: list[float], info: Any) -> list[float]:
        return _validate_range(info.field_name, value)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "position": self.position.to_payload(),
                "size": self.size.to_payload(),
                "x_range": [_r(self.x_range[0]), _r(self.x_range[1])],
                "y_range": [_r(self.y_range[0]), _r(self.y_range[1])],
                "grid": self.grid,
                "x_label": self.x_label,
                "y_label": self.y_label,
                "x_step": _r(self.x_step) if self.x_step is not None else None,
                "y_step": _r(self.y_step) if self.y_step is not None else None,
                "color": self.color or "#00D9FF",
            }
        )


class PlotFunctionArgs(StrictModel):
    """``board_plot_function`` -> ``plot_function`` (layer 5).

    The backend evaluates ``expression`` with the sandboxed sampler in
    :mod:`app.board.sampling` and injects the computed ``samples`` array; the
    model never supplies sample data.
    """

    coordinate_system_id: IdText = Field(
        description="Id returned by board_create_coordinate_system."
    )
    expression: Annotated[str, Field(min_length=1, max_length=MAX_EXPRESSION)] = Field(
        description="Math expression of x, e.g. 'x^2 - 3*x + 1', 'sin(x)', 'exp(-x)'."
    )
    x_domain: RangeTuple | None = Field(
        default=None, description="Optional sampling domain [min, max]; defaults to the axes range."
    )
    color: IllustrationColorStr | None = Field(default=None)
    stroke_width: StrokeWidth = Field(default=2.0)
    style: LineStyle = Field(default="solid")
    label: LabelText | None = Field(default=None)

    @field_validator("x_domain")
    @classmethod
    def _domain_ok(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        return _validate_range("x_domain", value)


class PlotPointsArgs(StrictModel):
    """``board_plot_points`` -> ``plot_points`` (layer 5)."""

    coordinate_system_id: IdText
    points: Annotated[
        list[DataPoint], Field(min_length=1, max_length=MAX_DATA_POINTS)
    ] = Field(description=f"1..{MAX_DATA_POINTS} points in data coordinates.")
    color: IllustrationColorStr | None = Field(default=None)

    def build_payload(self) -> dict[str, Any]:
        ordered = sorted(self.points, key=lambda point: point.x)
        return _clean(
            {
                "coordinate_system_id": self.coordinate_system_id,
                "points": [point.to_payload() for point in ordered],
                "color": self.color or "#2979FF",
            }
        )


class AddGraphLabelArgs(StrictModel):
    """``board_add_graph_label`` -> ``add_graph_label`` (layer 5)."""

    coordinate_system_id: IdText
    at: DataPoint = Field(description="Anchor point in data coordinates.")
    text: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)] = Field(
        description="Label text (<=300 chars)."
    )
    color: IllustrationColorStr | None = Field(default=None)
    with_leader: bool = Field(default=False)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "coordinate_system_id": self.coordinate_system_id,
                "at": {"x": _r(self.at.x), "y": _r(self.at.y)},
                "text": self.text,
                "color": self.color or "#FFD740",
                "with_leader": self.with_leader,
            }
        )


# ---------------------------------------------------------------------------
# board tool arguments: management / annotations (layer 6)
# ---------------------------------------------------------------------------


class EraseArgs(StrictModel):
    """``board_erase`` -> ``erase``."""

    scope: Literal["all", "region"] = Field(description="Erase everything or one region.")
    region: Region | None = Field(
        default=None, description="Required when scope=region, forbidden otherwise."
    )

    @model_validator(mode="after")
    def _region_matches_scope(self) -> "EraseArgs":
        if self.scope == "region" and self.region is None:
            raise ValueError("erase with scope=region requires region")
        if self.scope == "all" and self.region is not None:
            raise ValueError("region is only valid when scope=region")
        return self

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "scope": self.scope,
                "region": self.region.to_payload() if self.region else None,
            }
        )


class EraseElementArgs(StrictModel):
    """``board_erase_element`` -> ``erase_element``; target must exist."""

    element_id: IdText = Field(description="Existing element id to remove.")


class HighlightArgs(StrictModel):
    """``board_highlight`` -> ``highlight``; annotation referencing existing ids."""

    target_ids: Annotated[list[IdText], Field(min_length=1, max_length=MAX_ITEMS)] = Field(
        description="1..20 existing element ids to annotate."
    )
    style: HighlightStyle = Field(default="box")
    color: ColorStr | None = Field(default=None)
    label: Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)] | None = Field(default=None)
    # ``reveal`` annotations are cue-gated diagram stages: they carry no visual
    # annotation, they tell the client which staged part of a draw_plan to show.
    stage: Annotated[int, Field(ge=1, le=12)] | None = Field(default=None)
    plan_element_id: IdText | None = Field(default=None)
    duration_ms: Annotated[int, Field(ge=200, le=6000)] | None = Field(default=None)

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "target_ids": list(self.target_ids),
                "style": self.style,
                "color": self.color if self.style == "reveal" else (self.color or "yellow"),
                "label": self.label,
                "stage": self.stage,
                "plan_element_id": self.plan_element_id,
                "duration_ms": self.duration_ms,
            }
        )


# ---------------------------------------------------------------------------
# new: direct realtime board writing (Phase 2 / §7 lecturer instructions)
# ---------------------------------------------------------------------------

def _clean_latex_source(text: str) -> str:
    """Extract pure math source for the ``latex`` payload field.

    Equation-style writes carry the model's full text (often ``\\(...\\)``
    wrapped, sometimes with a prose prefix like "Final answer: …"). The
    client's TeX parser needs bare math source, so unwrap the first math
    segment's delimiters; the prose remains available in ``text`` for the
    rich renderer. Undelimited text passes through unchanged.
    """
    s = str(text or "").strip()
    for open_d, close_d in ((r"\(", r"\)"), ("$$", "$$"), (r"\[", r"\]"), ("$", "$")):
        start = s.find(open_d)
        if start == -1:
            continue
        end = s.find(close_d, start + len(open_d))
        if end == -1:
            continue
        inner = s[start + len(open_d):end].strip()
        if inner:
            return inner
    return s


class WriteOnBoardArgs(StrictModel):
    """``write_on_board`` -> ``write_text`` / ``write_heading``.

    Board text written directly by the realtime tutor. Supports headings,
    paragraphs, definitions, lists, text and LaTeX formulas.
    """

    text: BoardWriteText = Field(
        description=(
            "Teaching content to write on the board. May be a heading, paragraph, "
            "definition, bullet/numbered list, plain text, or a LaTeX formula. "
            "Write real teaching content (not meta narration). Inside sentences, "
            "put short mathematics in \\(...\\) (e.g. \\(x = \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}\\)), "
            "important formulas as $$...$$ display blocks, **bold** only the key term being "
            "taught, and ==highlight== only the one phrase students must remember. "
            "Use markup sparingly and purposefully; ordinary explanation stays plain text."
        )
    )
    style: Literal[
        "h1", "h2", "h3", "h4", "h5", "h6",
        "body", "paragraph", "small", "equation", "label",
        "definition", "list", "bullet_list", "numbered_list",
    ] = Field(
        default="body",
        description=(
            "Content style: h1..h6, body/paragraph, definition, list/bullet_list/numbered_list, "
            "equation (LaTeX), label, small. h1 renders at H2 size for readability."
        ),
    )
    color: ColorStr | None = Field(default=None, description="Text colour; chalk role or #RRGGBB.")
    font_scale: FontScale = Field(
        default=1.08,
        description="Slightly enlarged default text scale (0.5-2.5).",
    )
    bold: bool = Field(
        default=False,
        description="Render the text in bold (recommended for definitions and emphasized keywords).",
    )
    highlight: bool = Field(default=False, description="Whether to highlight the written text.")
    highlight_color: ColorStr | None = Field(
        default=None, description="Highlight colour; chalk role or #RRGGBB."
    )
    underline: bool | None = Field(
        default=None, description="Whether to underline the written text."
    )
    position: Literal["next_line", "left", "center", "right"] = Field(
        default="next_line",
        description=(
            "Semantic placement hint; the server places content on the board and keeps layout safe."
        ),
    )
    writing_style: Literal["progressive", "instant"] = Field(
        default="progressive",
        description="progressive = animate as if writing; instant = appear immediately.",
    )
    related_concept: IdText | None = Field(
        default=None, description="Optional lesson concept identifier."
    )
    anchor_phrase: Annotated[str, Field(min_length=1, max_length=160)] | None = Field(
        default=None,
        description=(
            "The exact short phrase you are about to SAY aloud as this content "
            "should appear (e.g. the key term or the first words of its "
            "explanation). The board reveal is synchronized to your speech at "
            "this phrase; omit it and the server derives an anchor from the text."
        ),
    )
    side_preference: Literal["auto", "left", "right"] = Field(
        default="auto",
        description="Preferred horizontal side when space allows. 'auto' lets layout decide.",
    )

    def _heading_level(self) -> int:
        """Return the rendered heading level; H1 requests are clamped to H2."""
        style = self.style.strip().lower()
        if style in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            return max(2, min(6, int(style[1:])))
        return 0

    def build_payload(self) -> dict[str, Any]:
        """Build a write_text-compatible payload with semantic layout hints."""
        style = self.style.strip().lower()
        text = self.text
        heading_level = self._heading_level()

        payload: dict[str, Any] = {
            "text": text,
            "color": self.color or (
                "blue" if heading_level > 0 or style == "definition" else "primary"
            ),
            "font_scale": self.font_scale,
            "bold": self.bold or style == "definition",
            "highlight": self.highlight,
            "highlight_color": self.highlight_color or "yellow",
            "underline": self.underline if self.underline is not None else heading_level > 0,
            "writing_style": self.writing_style,
            "related_concept": self.related_concept,
            # Semantic layout hints consumed by BlackboardLayoutManager.
            "position_hint": self.position,
            "side_preference": self.side_preference,
        }

        if heading_level > 0:
            payload["style"] = "subheading"
            payload["heading_level"] = heading_level
        elif style == "equation":
            payload["style"] = "equation"
            payload["latex"] = _clean_latex_source(text)
        elif style in {"definition"}:
            payload["style"] = "definition"
        elif style in {"list", "bullet_list", "numbered_list"}:
            payload["style"] = style
        elif style == "label":
            payload["style"] = "label"
        elif style == "small":
            payload["style"] = "small"
        else:
            payload["style"] = "body"

        # Provide a conservative default position; layout manager will override.
        payload.setdefault("position", {"x": 0.08, "y": 0.08})
        return payload


# ---------------------------------------------------------------------------
# illustration tool (single public board illustration tool)
# ---------------------------------------------------------------------------

class IllustrateOnBoardArgs(StrictModel):
    """``illustrate_on_board`` -> generate and display an SVG illustration."""

    visual_brief: Annotated[str, Field(min_length=4, max_length=1600)] = Field(
        description=(
            "Concrete visual brief: what to draw (diagram/chart/structure/process), "
            "key labels, arrows, equations, viewpoint/cross-section, and important details. "
            "Be specific and accurate."
        )
    )
    context: Any = Field(
        default=None,
        description="Optional extra context (region_hint, focus).",
    )
    related_concept: IdText | None = Field(default=None)
    plan: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional structured drawing plan authored inline (clasrum.drawing v1) "
            "so the diagram renders instantly with no server generation delay. "
            "Shape: {protocol:'clasrum.drawing', version:1, title?, elements:[...]}. "
            "Each element: {id, kind, geometry, style?, stage?}. Kinds/geometry: "
            "line{start{x,y},end{x,y}}; rectangle{position{x,y},size{w,h}}; "
            "ellipse{center{x,y},rx,ry}; arc{center,rx,ry,start_angle,sweep_angle}; "
            "polyline/polygon{points:[{x,y}],closed?}; arrow{start,end,curve?}; "
            "text{text,position{x,y},size?{w,h},align?}; path{segments:[{op,point?/control?/c1?/c2?/center?}]}. "
            "Coordinates normalized 0..1. Style: {stroke_color, stroke_width, fill_color (closed kinds only)}. "
            "Keep diagrams simple (<=10 elements, short labels). Omit to generate from visual_brief as before."
        ),
    )
    anchor_phrase: Annotated[str, Field(min_length=1, max_length=160)] | None = Field(
        default=None,
        description=(
            "The exact short phrase you are about to SAY aloud as this visual "
            "should appear (its spoken introduction). The reveal is synchronized "
            "to your speech at this phrase; omit it to derive one from the brief."
        ),
    )
    # Legacy fields accepted for backward compatibility (ignored by SVG pipeline).
    visual_type: str | None = Field(default=None, exclude=True)
    instruction: str | None = Field(default=None, exclude=True)
    complexity: str | None = Field(default=None, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_instruction(cls, value: Any) -> Any:
        """Accept legacy instruction/intent fields used by older callers."""
        if isinstance(value, dict):
            data = dict(value)
            if not str(data.get("visual_brief") or "").strip():
                for key in ("instruction", "intent", "prompt", "description"):
                    v = data.get(key)
                    if isinstance(v, str) and v.strip():
                        data["visual_brief"] = v.strip()
                        break
            return data
        return value

    def build_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "visual_brief": self.visual_brief,
            "context": self.context,
            "related_concept": self.related_concept,
        }
        if self.plan is not None:
            payload["plan"] = self.plan
        return payload


# Backward-compat aliases for internal/legacy code paths.
CreateSvgIllustrationArgs = IllustrateOnBoardArgs


class CreateBoardVisualArgs(IllustrateOnBoardArgs):
    """Legacy alias; consolidated into illustrate_on_board SVG pipeline."""

    visual_type: str | None = Field(default="diagram")
    instruction: str | None = Field(default=None)
    complexity: str | None = Field(default="detailed")


class ClearArgs(StrictModel):
    """``board_clear`` -> ``clear`` (wipes the whole document)."""

    def build_payload(self) -> dict[str, Any]:
        return {}


class MoveElementArgs(StrictModel):
    """``board_move_element`` -> ``move_element``; target must exist."""

    element_id: IdText = Field(description="Existing element id to move.")
    position: Position | None = Field(default=None, description="Absolute new position.")
    delta: Delta | None = Field(default=None, description="Relative translation.")

    @model_validator(mode="after")
    def _has_movement(self) -> "MoveElementArgs":
        if self.position is None and self.delta is None:
            raise ValueError("move_element requires position or delta")
        return self

    def build_payload(self) -> dict[str, Any]:
        return _clean(
            {
                "position": self.position.to_payload() if self.position else None,
                "delta": self.delta.to_payload() if self.delta else None,
            }
        )


# ---------------------------------------------------------------------------
# lesson tool arguments (LangGraph actions, not board events)
# ---------------------------------------------------------------------------


class LessonNextConceptArgs(StrictModel):
    """``lesson_next_concept`` — advance the teaching state to the next concept."""

    target_concept_id: Annotated[str, Field(min_length=1, max_length=240)] | None = Field(
        default=None, description="Optional explicit concept id to jump to."
    )
    reason: Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)] | None = Field(
        default=None, description="Why the lesson is advancing (shown in feedback)."
    )


class LessonUpdateProgressArgs(StrictModel):
    """``lesson_update_progress`` — record observed progress / understanding."""

    concept_id: Annotated[str, Field(min_length=1, max_length=240)] | None = Field(
        default=None, description="Concept this progress refers to."
    )
    progress: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] | None = Field(
        default=None, description="Overall progress 0..1 (server recomputes from concepts)."
    )
    understanding_score: Annotated[
        float, Field(ge=0.0, le=1.0, allow_inf_nan=False)
    ] | None = Field(default=None, description="Observed understanding 0..1.")
    note: Annotated[str, Field(min_length=1, max_length=MAX_NOTES)] | None = Field(
        default=None, description="Short factual observation about the student."
    )


class LessonAskQuestionArgs(StrictModel):
    """``lesson_ask_question`` — ask the student a question (no board mutation)."""

    question: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="The question to ask, in plain language."
    )
    concept: Annotated[str, Field(min_length=1, max_length=240)] | None = Field(
        default=None, description="Concept id or title the question tests."
    )
    expected_answer: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="Model answer used later for evaluation."
    )


class LessonCheckAnswerArgs(StrictModel):
    """``lesson_check_answer`` — evaluate the student's answer to a question."""

    student_answer: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)] = Field(
        description="What the student answered."
    )
    verdict: Literal[
        "correct", "partially_correct", "incorrect", "incomplete", "unclear"
    ] | None = Field(
        default=None,
        description=(
            "Your evaluation of the reasoning: correct | partially_correct "
            "(right method, minor slip) | incorrect | incomplete (student is "
            "still solving — do NOT treat as a final wrong answer) | unclear "
            "(could not be understood — clarify instead of penalizing)."
        ),
    )
    correct: bool | None = Field(
        default=None,
        description="Legacy boolean (used only when verdict is omitted).",
    )
    question_id: Annotated[str, Field(min_length=1, max_length=MAX_ID)] | None = Field(
        default=None, description="Id returned by lesson_ask_question when known."
    )
    concept: Annotated[str, Field(min_length=1, max_length=240)] | None = Field(
        default=None, description="Concept id or title being assessed."
    )
    feedback: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="Short, specific feedback for the student."
    )


class WaitForStudentArgs(StrictModel):
    """``wait_for_student`` — pause automatic teaching and listen for an answer."""

    reason: Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)] = Field(
        default="I need the student's answer before continuing.",
        description="Why the lesson must pause here.",
    )
    wait_kind: Literal["answer", "classwork", "thinking", "clarification"] = Field(
        default="answer",
        description=(
            "answer = one direct question; classwork = student is working "
            "through a set task (long wait, never auto-completed by silence); "
            "thinking = give thinking time before they speak; clarification = "
            "they may ask you to repeat/explain differently."
        ),
    )
    timeout_seconds: Annotated[int, Field(ge=5, le=600)] | None = Field(
        default=None,
        description="Optional explicit wait timeout override in seconds.",
    )


class ClassworkQuestionArgs(StrictModel):
    """One classwork question (voice-submitted in realtime lessons)."""

    prompt: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="The question/task to present (also write it on the board)."
    )
    kind: Literal[
        "calculation", "multiple_choice", "short_answer", "working_steps", "explanation"
    ] = Field(default="short_answer")
    expected_answer: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(
        default=None,
        description="Model answer for backend verification (numbers verified server-side).",
    )


class LessonStartClassworkArgs(StrictModel):
    """``lesson_start_classwork`` — begin a tracked classwork set."""

    title: Annotated[str, Field(min_length=1, max_length=240)] = Field(
        description="Short classwork title."
    )
    instructions: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="What the student should do and how to submit (by voice)."
    )
    questions: list[ClassworkQuestionArgs] = Field(
        min_length=1,
        max_length=12,
        description="Questions in order; presented one at a time.",
    )
    concept: Annotated[str, Field(min_length=1, max_length=240)] | None = Field(
        default=None, description="Concept id or title this classwork practises."
    )


class LessonSubmitClassworkArgs(StrictModel):
    """``lesson_submit_classwork`` — record+evaluate the current item answer."""

    student_answer: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)] = Field(
        description="Exactly what the student answered/submitted (voice transcript)."
    )
    verdict: Literal[
        "correct", "partially_correct", "incorrect", "incomplete", "unclear"
    ] | None = Field(
        default=None,
        description="Your evaluation (backend verifies numeric answers independently).",
    )
    correct: bool | None = Field(default=None, description="Legacy boolean when verdict omitted.")
    feedback: Annotated[str, Field(min_length=1, max_length=1000)] | None = Field(
        default=None, description="Specific feedback on their reasoning."
    )


class LessonAdvanceClassworkArgs(StrictModel):
    """``lesson_advance_classwork`` — move to the next classwork item (or finish)."""


class LessonRevisitConceptArgs(StrictModel):
    """``lesson_revisit_concept`` — go back to a concept and re-teach it."""

    concept_id: Annotated[str, Field(min_length=1, max_length=240)] = Field(
        description="Concept id or title to revisit."
    )
    reason: Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)] | None = Field(
        default=None
    )


class LessonFinishArgs(StrictModel):
    """``lesson_finish`` — end the lesson and summarise it."""

    summary: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)] = Field(
        description="Short spoken summary of what was covered and how it went."
    )
    reason: Annotated[str, Field(min_length=1, max_length=MAX_SHORT_TEXT)] | None = Field(
        default=None
    )


# ---------------------------------------------------------------------------
# intent tool arguments (realtime-facing, routed to the Board Director)
# ---------------------------------------------------------------------------


class BoardIntentArgs(StrictModel):
    """``board_intent`` — request a visual update to the blackboard."""

    intent: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="What should appear or change on the board, in plain language."
    )
    focus: Literal["none", "new_content", "region"] = Field(
        default="new_content",
        description="Whether to focus on new content, a region, or nothing specific.",
    )
    region_hint: Literal["left", "right", "top", "bottom", "center", "bottom_left", "bottom_right"] | None = (
        Field(default=None, description="Preferred board region for the new content.")
    )


class BoardHighlightIntentArgs(StrictModel):
    """``board_highlight`` (intent) — highlight an existing board element."""

    target: IdText = Field(description="Label or element id of the board element to highlight.")
    style: Literal["box", "underline", "pulse", "circle"] = Field(
        default="box", description="Highlight presentation style."
    )


class BoardClearRegionArgs(StrictModel):
    """``board_clear_region`` — clear existing board content."""

    scope: Literal["all", "region"] = Field(description="Clear the whole board or one region.")
    region: Literal["left", "right", "top", "bottom", "center", "bottom_left", "bottom_right"] | None = (
        Field(default=None, description="Region to clear when scope='region'.")
    )

    @model_validator(mode="after")
    def _region_matches_scope(self) -> "BoardClearRegionArgs":
        if self.scope == "region" and self.region is None:
            raise ValueError("board_clear_region with scope=region requires region")
        if self.scope == "all" and self.region is not None:
            raise ValueError("region is only valid when scope=region")
        return self


# ---------------------------------------------------------------------------
# tool specification table
# ---------------------------------------------------------------------------

BoardTargetMode = Literal["new", "existing", "none"]


class ToolSpec(StrictModel):
    """One registry entry: Qwen-facing schema + mapping to a board event type."""

    name: str
    kind: Literal["board", "lesson", "intent"]
    event_type: str | None
    target_mode: BoardTargetMode
    args_model: type[BaseModel]
    description: str
    #: For existing-element tools: element types the target may have (empty = any).
    allowed_element_types: tuple[str, ...] = ()
    #: Whether this tool is exposed to the realtime conversational model. The 22
    #: low-level board tools remain executable internally but are hidden from the
    #: realtime session in favour of the intent tools.
    exposed_to_realtime: bool = True

    def openai_schema(self, *, compact: bool = False) -> dict[str, Any]:
        return openai_tool_schema(self.name, self.description, self.args_model, compact=compact)


# (name, event_type, target_mode, args_model, description, allowed element types)
# Board tools: only write_on_board is exposed to the realtime tutor.
# The remaining low-level tools stay internal for compatibility/tests.
_BOARD_SPECS: tuple[tuple[str, str, BoardTargetMode, type[BaseModel], str, tuple[str, ...]], ...] = (
    (
        "board_write_text",
        "write_text",
        "new",
        WriteTextArgs,
        "Write a block of chalk text (body/heading/subheading/label/caption/note/code).",
        (),
    ),
    (
        "board_write_heading",
        "write_heading",
        "new",
        WriteHeadingArgs,
        "Write a heading at H2 size.",
        (),
    ),
    (
        "board_write_definition",
        "write_definition",
        "new",
        WriteDefinitionArgs,
        "Write a formal definition with a highlighted term.",
        (),
    ),
    (
        "board_write_bullet_list",
        "write_bullet_list",
        "new",
        WriteBulletListArgs,
        "Write 1-20 bullet or numbered points.",
        (),
    ),
    (
        "board_update_text",
        "update_text",
        "existing",
        UpdateTextArgs,
        "Replace text/style/color/position of an existing text element.",
        ("write_text", "write_heading", "write_definition", "write_bullet_list"),
    ),
    (
        "board_write_equation",
        "write_equation",
        "new",
        WriteEquationArgs,
        "Write a LaTeX equation. Use standard LaTeX math syntax without $ delimiters.",
        (),
    ),
    (
        "board_update_equation",
        "update_equation",
        "existing",
        UpdateEquationArgs,
        "Replace the LaTeX of an existing equation element.",
        ("write_equation",),
    ),
    (
        "board_highlight_equation",
        "highlight_equation",
        "existing",
        HighlightEquationArgs,
        "Draw attention to an existing equation.",
        ("write_equation",),
    ),
    (
        "board_draw_line",
        "draw_line",
        "new",
        DrawLineArgs,
        "Draw a straight line between two normalized points.",
        (),
    ),
    (
        "board_draw_shape",
        "draw_shape",
        "new",
        DrawShapeArgs,
        "Draw a shape primitive.",
        (),
    ),
    (
        "board_draw_path",
        "draw_path",
        "new",
        DrawPathArgs,
        "Draw a freehand smooth path from 2+ normalized points.",
        (),
    ),
    (
        "board_draw_arrow",
        "draw_arrow",
        "new",
        DrawArrowArgs,
        "Draw an arrow between two normalized points.",
        (),
    ),
    (
        "board_draw_diagram",
        "draw_diagram",
        "new",
        DrawDiagramArgs,
        "Draw a labelled node/edge diagram.",
        (),
    ),
    (
        "board_create_coordinate_system",
        "create_coordinate_system",
        "new",
        CreateCoordinateSystemArgs,
        "Create a 2D coordinate system / plot area.",
        (),
    ),
    (
        "board_plot_function",
        "plot_function",
        "new",
        PlotFunctionArgs,
        "Plot y = f(x) on an existing coordinate system.",
        (),
    ),
    (
        "board_plot_points",
        "plot_points",
        "new",
        PlotPointsArgs,
        "Plot labelled data points on an existing coordinate system.",
        (),
    ),
    (
        "board_add_graph_label",
        "add_graph_label",
        "new",
        AddGraphLabelArgs,
        "Add a text label at a data-coordinate point on an existing coordinate system.",
        (),
    ),
    (
        "board_erase",
        "erase",
        "new",
        EraseArgs,
        "Erase the whole board or a rectangular region.",
        (),
    ),
    (
        "board_erase_element",
        "erase_element",
        "existing",
        EraseElementArgs,
        "Remove one existing element by id.",
        (),
    ),
    (
        "board_clear",
        "clear",
        "none",
        ClearArgs,
        "Wipe the entire board document.",
        (),
    ),
    (
        "board_move_element",
        "move_element",
        "existing",
        MoveElementArgs,
        "Move an existing element.",
        (),
    ),
    # -----------------------------------------------------------------------
    # Public board tool #1: write_on_board
    # -----------------------------------------------------------------------
    (
        "write_on_board",
        "write_text",  # maps to write_text event; heading styles map inside build_payload
        "new",
        WriteOnBoardArgs,
        "Write one short board line (text/LaTeX).",
        (),
    ),
)

_LESSON_SPECS: tuple[tuple[str, type[BaseModel], str], ...] = (
    (
        "lesson_next_concept",
        LessonNextConceptArgs,
        "Advance checkpoint.",
    ),
    (
        "lesson_update_progress",
        LessonUpdateProgressArgs,
        "Record a brief evidence-based progress note (optional; do not spam).",
    ),
    (
        "lesson_ask_question",
        LessonAskQuestionArgs,
        "Ask one clear question.",
    ),
    (
        "lesson_check_answer",
        LessonCheckAnswerArgs,
        "Evaluate answer; feedback after.",
    ),
    (
        "lesson_revisit_concept",
        LessonRevisitConceptArgs,
        "Re-teach earlier checkpoint differently.",
    ),
    (
        "lesson_start_classwork",
        LessonStartClassworkArgs,
        "Start classwork; write Q1, then wait (classwork).",
    ),
    (
        "lesson_submit_classwork",
        LessonSubmitClassworkArgs,
        "Evaluate current classwork answer.",
    ),
    (
        "lesson_advance_classwork",
        LessonAdvanceClassworkArgs,
        "Advance evaluated classwork item.",
    ),
    (
        "lesson_finish",
        LessonFinishArgs,
        "Finish with short spoken summary.",
    ),
)

# (name, args_model, description) — internal intent/control tools.
# Only wait_for_student (control) is exposed to realtime: live lessons are
# TEXT-ONLY (no diagram generation in the realtime session — teaching is
# headings/definitions/bullets/equations via write_on_board with LaTeX).
# illustrate_on_board remains registered for internal/graph callers only.
_INTENT_SPECS: tuple[tuple[str, type[BaseModel], str], ...] = (
    (
        "illustrate_on_board",
        IllustrateOnBoardArgs,
        "Generate and display an SVG illustration/diagram on the board. Use it "
        "ONLY when a picture genuinely helps (structure, process, comparison, "
        "geometry). Give a concrete visual_brief with the labels, arrows and "
        "key relationships to show. Generation runs in the background: continue "
        "speaking; the labeled illustration appears on the board by itself.",
    ),
    (
        "board_intent",
        BoardIntentArgs,
        "Legacy internal visual intent (not exposed to realtime).",
    ),
    (
        "board_clear_region",
        BoardClearRegionArgs,
        "Internal/legacy clear-region tool (not exposed to realtime).",
    ),
    (
        "wait_for_student",
        WaitForStudentArgs,
        "Pause; unlock microphone after a direct question genuinely "
        "needing an answer in the same response (never rhetorical).",
    ),
)

# Special: internal low-level highlight execution/legacy schema.
_BOARD_HIGHLIGHT_SPEC = ToolSpec(
    name="board_highlight",
    kind="board",
    event_type="highlight",
    target_mode="new",
    args_model=BoardHighlightIntentArgs,
    description="Internal/legacy highlight tool (not exposed to realtime).",
    exposed_to_realtime=False,
)

# Low-level board tools remain executable internally for compatibility/tests.
# write_on_board is the only exposed low-level board tool; illustrations are
# exposed as the higher-level `illustrate_on_board` intent tool below.
_PUBLIC_BOARD_TOOL_NAMES = {"write_on_board"}

_INTERNAL_BOARD_SPECS: tuple[ToolSpec, ...] = tuple(
    ToolSpec(
        name=name,
        kind="board",
        event_type=event_type,
        target_mode=target_mode,
        args_model=args_model,
        description=description,
        allowed_element_types=allowed,
        exposed_to_realtime=name in _PUBLIC_BOARD_TOOL_NAMES,
    )
    for name, event_type, target_mode, args_model, description, allowed in _BOARD_SPECS
)

_INTENT_TOOL_SPECS: tuple[ToolSpec, ...] = tuple(
    ToolSpec(
        name=name,
        kind="intent",
        event_type=None,
        target_mode="none",
        args_model=args_model,
        description=description,
        exposed_to_realtime=(name == "wait_for_student"),
    )
    for name, args_model, description in _INTENT_SPECS
) + (_BOARD_HIGHLIGHT_SPEC,)

_LESSON_TOOL_SPECS: tuple[ToolSpec, ...] = tuple(
    ToolSpec(
        name=name,
        kind="lesson",
        event_type=None,
        target_mode="none",
        args_model=args_model,
        description=description,
        # lesson_update_progress stays executable internally (REST/tests) but
        # is not sent to Qwen: the classroom pipeline records no understanding
        # scores, and checkpoint progression carries the needed state.
        exposed_to_realtime=(name != "lesson_update_progress"),
    )
    for name, args_model, description in _LESSON_SPECS
)

TOOL_SPECS: tuple[ToolSpec, ...] = _INTENT_TOOL_SPECS + _INTERNAL_BOARD_SPECS + _LESSON_TOOL_SPECS
TOOL_SPECS_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}

BOARD_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS if spec.kind == "board")
INTENT_TOOL_NAMES: tuple[str, ...] = (
    "board_intent",
    "board_highlight",
    "board_clear_region",
    "wait_for_student",
)
LESSON_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS if spec.kind == "lesson")
ALL_TOOL_NAMES: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS)
INTERNAL_BOARD_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name
    for spec in TOOL_SPECS
    if spec.kind == "board" and (not spec.exposed_to_realtime or spec.name == "board_highlight")
)
REALTIME_TOOL_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in TOOL_SPECS if spec.exposed_to_realtime
)

#: tool -> board event type (used by contract-parity tests and the registry).
BOARD_TOOL_EVENT_TYPES: dict[str, str] = {
    spec.name: spec.event_type for spec in TOOL_SPECS if spec.kind == "board" and spec.event_type
}


# ---------------------------------------------------------------------------
# JSON schema emission (OpenAI/Qwen function-tool format)
# ---------------------------------------------------------------------------

_STRIP_KEYS = {"title", "default", "examples", "$defs", "discriminator"}


def _inline_refs(node: Any, defs: dict[str, Any], depth: int = 0) -> Any:
    """Recursively inline ``$defs`` refs so providers without local refs work."""
    if depth > 12:  # defensive: argument models are shallow by construction
        return node
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = defs.get(ref.split("/")[-1], {})
                merged = _inline_refs(target, defs, depth + 1)
                if isinstance(merged, dict):
                    node = {**merged, **{k: v for k, v in node.items() if k != "$ref"}}
        return {k: _inline_refs(v, defs, depth + 1) for k, v in node.items() if k not in _STRIP_KEYS}
    if isinstance(node, list):
        return [_inline_refs(item, defs, depth + 1) for item in node]
    return node


def _clean_json_schema(node: Any) -> Any:
    """Collapse ``anyOf: [X, null]`` to ``X`` and strip metadata noise."""
    if isinstance(node, dict):
        node = {key: _clean_json_schema(value) for key, value in node.items()}
        any_of = node.get("anyOf")
        if isinstance(any_of, list):
            variants = [v for v in any_of if not (isinstance(v, dict) and v.get("type") == "null")]
            has_null = len(variants) != len(any_of)
            if len(variants) == 1:
                collapsed = variants[0]
                rest = {k: v for k, v in node.items() if k != "anyOf"}
                node = {**collapsed, **rest}
            elif len(variants) > 1:
                node["anyOf"] = variants
            if has_null:
                node.pop("default", None)
        if node.get("type") == "object":
            node.setdefault("additionalProperties", False)
            node.setdefault("properties", {})
        return node
    if isinstance(node, list):
        return [_clean_json_schema(item) for item in node]
    return node


_COMPACT_STRIP_KEYS = frozenset({
    "description", "pattern", "examples", "title", "default", "format",
    "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "multipleOf", "minItems", "maxItems",
})

#: Optional properties omitted from the *public* (Qwen) schema only. Server
#: validation still accepts them with defaults; the model simply is not
#: offered knobs it does not need for teaching.
_COMPACT_DROP_PROPERTIES: dict[str, frozenset[str]] = {
    "write_on_board": frozenset({"font_scale", "underline", "writing_style", "related_concept", "side_preference", "highlight_color", "color", "position", "bold", "highlight"}),
    "lesson_next_concept": frozenset({"reason", "target_concept_id"}),
    "lesson_ask_question": frozenset({"concept", "expected_answer"}),
    "lesson_check_answer": frozenset({"correct", "concept", "feedback"}),
    "lesson_revisit_concept": frozenset({"reason"}),
    "lesson_start_classwork": frozenset({"concept", "instructions"}),
    "lesson_submit_classwork": frozenset({"correct", "feedback"}),
    "lesson_finish": frozenset({"reason"}),
    "wait_for_student": frozenset({"timeout_seconds", "reason"}),
}
_COMPACT_STYLE_VALUES = ("h2", "body", "definition", "equation")


def _strip_compact(node: Any) -> Any:
    """Strip prose/validation-pattern metadata from a *public* tool schema.

    Server-side Pydantic validation is unchanged (the model still receives
    types, enums, required fields and numeric/string bounds); only text the
    model does not need to produce valid calls is removed from the wire
    schema sent to Qwen on every response.
    """
    if isinstance(node, dict):
        return {k: _strip_compact(v) for k, v in node.items() if k not in _COMPACT_STRIP_KEYS}
    if isinstance(node, list):
        return [_strip_compact(item) for item in node]
    return node


def openai_tool_schema(
    name: str, description: str, args_model: type[BaseModel], *, compact: bool = False
) -> dict[str, Any]:
    """Build one OpenAI-style function-tool schema from a pydantic argument model."""
    raw = args_model.model_json_schema(mode="validation")
    defs = raw.get("$defs", {})
    parameters = _clean_json_schema(_inline_refs(raw, defs))
    if compact:
        parameters = _strip_compact(parameters)
    parameters.pop("$defs", None)
    parameters.setdefault("type", "object")
    parameters.setdefault("additionalProperties", False)
    parameters.setdefault("properties", {})
    # ``required`` must be explicit per contract; pydantic already emits it, but
    # never let an empty required list disappear for zero-arg tools.
    if "required" not in parameters:
        parameters["required"] = []
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


def openai_tool_schemas() -> list[dict[str, Any]]:
    """All registered tool schemas (internal + public), in registry order."""
    return [spec.openai_schema() for spec in TOOL_SPECS]


def public_openai_tool_schemas() -> list[dict[str, Any]]:
    """Compact tool schemas exposed to the realtime conversational model.

    Only the 11 realtime tools are included; the 22 low-level board tools
    remain registered/executable internally but are NOT sent to Qwen. Public
    schemas are compact (short descriptions, no per-property prose/patterns)
    while server-side validation keeps the full Pydantic contracts.
    """
    schemas: list[dict[str, Any]] = []
    for spec in TOOL_SPECS:
        if not spec.exposed_to_realtime:
            continue
        schema = spec.openai_schema(compact=True)
        parameters = schema.get("function", {}).get("parameters", {})
        properties = parameters.get("properties", {}) if isinstance(parameters, dict) else {}
        drop = _COMPACT_DROP_PROPERTIES.get(spec.name, frozenset())
        for prop in drop:
            properties.pop(prop, None)
        if isinstance(parameters, dict) and isinstance(parameters.get("required"), list):
            parameters["required"] = [r for r in parameters["required"] if r not in drop]
        if spec.name == "wait_for_student" and isinstance(properties.get("wait_kind"), dict):
            enum = properties["wait_kind"].get("enum")
            if isinstance(enum, list):
                properties["wait_kind"]["enum"] = [v for v in ("answer", "classwork") if v in enum]
        if spec.name == "lesson_start_classwork":
            q_items = properties.get("questions", {}).get("items", {}) if isinstance(properties.get("questions"), dict) else {}
            q_props = q_items.get("properties", {}) if isinstance(q_items, dict) else {}
            q_props.pop("kind", None)
        if spec.name == "write_on_board" and isinstance(properties.get("style"), dict):
            enum = properties["style"].get("enum")
            if isinstance(enum, list):
                properties["style"]["enum"] = [v for v in _COMPACT_STYLE_VALUES if v in enum]
        schemas.append(schema)
    return schemas


__all__ = [
    "ALL_TOOL_NAMES",
    "BOARD_TOOL_EVENT_TYPES",
    "BOARD_TOOL_NAMES",
    "INTENT_TOOL_NAMES",
    "INTERNAL_BOARD_TOOL_NAMES",
    "LESSON_TOOL_NAMES",
    "REALTIME_TOOL_NAMES",
    "TOOL_SPECS",
    "TOOL_SPECS_BY_NAME",
    "ToolSpec",
    "StrictModel",
    "Position",
    "Size",
    "Delta",
    "Region",
    "DataPoint",
    "CanvasPoint",
    "RangeTuple",
    "ColorStr",
    "openai_tool_schema",
    "openai_tool_schemas",
    "public_openai_tool_schemas",
    # argument models
    "WriteTextArgs",
    "WriteHeadingArgs",
    "WriteDefinitionArgs",
    "WriteBulletListArgs",
    "UpdateTextArgs",
    "WriteEquationArgs",
    "UpdateEquationArgs",
    "HighlightEquationArgs",
    "DrawLineArgs",
    "DrawShapeArgs",
    "DrawPathArgs",
    "DrawArrowArgs",
    "DrawDiagramArgs",
    "CreateCoordinateSystemArgs",
    "PlotFunctionArgs",
    "PlotPointsArgs",
    "AddGraphLabelArgs",
    "EraseArgs",
    "EraseElementArgs",
    "HighlightArgs",
    "ClearArgs",
    "MoveElementArgs",
    "LessonNextConceptArgs",
    "LessonUpdateProgressArgs",
    "LessonAskQuestionArgs",
    "WaitForStudentArgs",
    "LessonCheckAnswerArgs",
    "LessonRevisitConceptArgs",
    "LessonFinishArgs",
    "BoardIntentArgs",
    "BoardHighlightIntentArgs",
    "BoardClearRegionArgs",
]
