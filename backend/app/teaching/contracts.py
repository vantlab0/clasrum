"""Strict wire contracts for the segment-based teaching architecture.

Authority: ``docs/CONTRACTS.md`` §12 and ``docs/adr/0001-segment-teaching.md``.

Design rules encoded here:

* The teaching model may only express **two** board tools: ``write`` and
  ``draw``.  Anything else is rejected by the discriminated union.
* DRAW never carries SVG.  It carries a *concept* + instruction; the SVG is
  produced by the independent drawing service.
* WRITE never carries generated markup.  It carries structured content that
  Flutter renders natively (text/LaTeX).
* Every model is ``extra="forbid"`` so a model that hallucinates an
  executable field (``svg``, ``commands``, ``code`` …) fails validation
  instead of leaking into the board.
* Lengths and counts are bounded so a runaway generation cannot exhaust the
  session, the socket or the renderer.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0"

#: Board/wire ids: UUIDs or provider-generated tokens.  Never free text.
ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"
IdStr = Annotated[str, Field(min_length=1, max_length=64, pattern=ID_PATTERN)]

MAX_SPEECH_CHARS = 4000
MAX_GOAL_CHARS = 300
MAX_OPERATIONS_PER_SEGMENT = 8
MAX_DRAWINGS_PER_SEGMENT = 3
MAX_ANCHORS_PER_SEGMENT = 8
MAX_LABELS = 12
MAX_LABEL_CHARS = 80
MAX_WRITE_CONTENT_CHARS = 5000
MAX_LATEX_CHARS = 1200
MAX_ROADMAP_SECTIONS = 12
MAX_ROADMAP_OBJECTIVES = 8
MAX_SPECULATIVE_SEGMENTS = 2
MAX_QUESTION_CHARS = 2000

ContentType = Literal[
    "heading",
    "subheading",
    "definition",
    "explanation",
    "bullet_list",
    "numbered_steps",
    "equation",
    "chemical_equation",
    "formula",
    "variables",
    "derivation",
    "example",
    "table",
    "note",
    "label",
]
CompletionPolicy = Literal[
    "speech_and_required_board_ops",
    "speech_only",
    "board_ops_only",
    "manual",
]
VisualStyle = Literal["educational_freehand"]
Complexity = Literal["simple", "medium", "detailed"]
PreferredRegion = Literal["auto", "top", "center", "left", "right", "bottom"]


class TeachingModel(BaseModel):
    """Base for every contract: strict, immutable, no unknown fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


# ---------------------------------------------------------------------------
# speech + anchors
# ---------------------------------------------------------------------------


class SpeechSpec(TeachingModel):
    """What the tutor says for one segment.

    ``delivery_hints`` is a flat bag of provider-agnostic hints
    (``pace``, ``emphasis``, ``pause_after_ms`` …).  Nested structures are
    rejected: hints are forwarded to the speech provider, never executed.
    """

    text: str = Field(min_length=1, max_length=MAX_SPEECH_CHARS)
    language: str = Field(default="en", min_length=2, max_length=16)
    delivery_hints: dict[str, str | int | float | bool] = Field(default_factory=dict)

    @field_validator("delivery_hints")
    @classmethod
    def _bounded_hints(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 12:
            raise ValueError("at most 12 delivery hints are allowed")
        for key, item in value.items():
            if not re.match(r"^[a-z][a-z0-9_]{0,31}$", key):
                raise ValueError(f"invalid delivery hint key {key!r}")
            if isinstance(item, str) and len(item) > 120:
                raise ValueError(f"delivery hint {key!r} is too long")
        return value


class Anchor(TeachingModel):
    """Binds one spoken phrase to one or more board operations."""

    anchor_id: IdStr
    phrase: str = Field(min_length=1, max_length=160)
    operation_ids: list[IdStr] = Field(min_length=1, max_length=MAX_OPERATIONS_PER_SEGMENT)
    mode: Literal["phrase", "sequence"] = "phrase"

    @field_validator("operation_ids")
    @classmethod
    def _unique_operations(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("anchor operation_ids must be unique")
        return value


# ---------------------------------------------------------------------------
# WRITE + DRAW: the only two teaching tools
# ---------------------------------------------------------------------------


class WriteStyle(TeachingModel):
    font_size: int = Field(default=28, ge=12, le=96)
    emphasis: Literal["normal", "strong", "subtle"] = "normal"
    alignment: Literal["left", "center", "right"] = "left"
    color_role: str | None = Field(default=None, max_length=32)


class TableColumn(TeachingModel):
    """One structured table column (backend/renderer decides final width)."""

    key: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_.:-]+$")
    label: str | None = Field(default=None, max_length=60)
    width_flex: float = Field(default=1.0, ge=0.25, le=4.0)
    alignment: Literal["left", "center", "right"] = "left"


class TableCell(TeachingModel):
    """A cell holds plain text, LaTeX, or both (text as the accessible label)."""

    text: str = Field(default="", max_length=500)
    latex: str | None = Field(default=None, max_length=300)
    header: bool = False
    colspan: int = Field(default=1, ge=1, le=4)
    alignment: Literal["left", "center", "right"] | None = None

    @model_validator(mode="after")
    def _has_content(self) -> "TableCell":
        if not self.text.strip() and not (self.latex or "").strip():
            raise ValueError("table cell must contain text or latex")
        if self.latex and ("<" in self.latex or ">" in self.latex):
            raise ValueError("table cell latex must not contain angle brackets")
        return self


class TableRow(TeachingModel):
    cells: list[TableCell] = Field(min_length=1, max_length=8)


class TableData(TeachingModel):
    """Structured table content rendered natively by Flutter."""

    columns: list[TableColumn] = Field(min_length=1, max_length=6)
    rows: list[TableRow] = Field(min_length=1, max_length=30)
    header: bool = True
    caption: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _rows_fit_columns(self) -> "TableData":
        keys = [column.key for column in self.columns]
        if len(set(keys)) != len(keys):
            raise ValueError("table column keys must be unique")
        limit = len(self.columns)
        for index, row in enumerate(self.rows):
            spanned = sum(cell.colspan for cell in row.cells)
            if spanned > limit:
                raise ValueError(
                    f"table row {index} spans {spanned} columns but the table has {limit}"
                )
        return self


class Placement(TeachingModel):
    preferred_region: PreferredRegion = "auto"
    page_id: IdStr | None = None


class WriteTrigger(TeachingModel):
    type: Literal["immediate", "speech_anchor"] = "immediate"
    anchor_id: IdStr | None = None

    @model_validator(mode="after")
    def _anchor_required(self) -> "WriteTrigger":
        if self.type == "speech_anchor" and not self.anchor_id:
            raise ValueError("speech_anchor trigger requires anchor_id")
        return self


class WriteOperation(TeachingModel):
    """Structured textual/mathematical board content (never SVG)."""

    tool: Literal["write"] = "write"
    operation_id: IdStr
    content_type: ContentType
    content: str = Field(default="", max_length=MAX_WRITE_CONTENT_CHARS)
    format: Literal["plain", "markdown", "latex", "table"] = "plain"
    table: TableData | None = None
    style: WriteStyle = Field(default_factory=WriteStyle)
    placement: Placement = Field(default_factory=Placement)
    trigger: WriteTrigger = Field(default_factory=WriteTrigger)
    required: bool = True

    @model_validator(mode="after")
    def _validate_content(self) -> "WriteOperation":
        if not self.content.strip() and self.table is None:
            raise ValueError("write operation requires content or structured table data")
        if self.content_type == "table" and self.table is None and not self.content.strip():
            raise ValueError("table content type requires table data or text content")
        if self.table is not None and self.content_type != "table":
            raise ValueError("structured table data requires content_type='table'")
        if self.format == "latex":
            if len(self.content) > MAX_LATEX_CHARS:
                raise ValueError(f"latex content exceeds {MAX_LATEX_CHARS} characters")
            if "<" in self.content or ">" in self.content:
                raise ValueError("latex content must not contain angle brackets")
        if self.content_type in {"equation", "chemical_equation", "formula", "derivation"}:
            if self.format not in {"latex", "plain"}:
                raise ValueError("mathematical content must use latex or plain format")
        if self.content_type == "table" and self.table is None and self.format != "table":
            raise ValueError("legacy table content must use the table format")
        return self


class DrawOperation(TeachingModel):
    """A request for the independent SVG drawing service.

    Deliberately carries no SVG, no primitive Flutter instructions and no
    coordinates: the backend decides final placement.
    """

    tool: Literal["draw"] = "draw"
    operation_id: IdStr
    concept: str = Field(min_length=1, max_length=200)
    drawing_instruction: str = Field(min_length=1, max_length=1000)
    visual_style: VisualStyle = "educational_freehand"
    complexity: Complexity = "medium"
    labels: list[str] = Field(default_factory=list, max_length=MAX_LABELS)
    preferred_region: PreferredRegion = "auto"
    required: bool = True

    @field_validator("labels")
    @classmethod
    def _bounded_labels(cls, value: list[str]) -> list[str]:
        for label in value:
            if not label.strip():
                raise ValueError("drawing labels must not be empty")
            if len(label) > MAX_LABEL_CHARS:
                raise ValueError(f"drawing label exceeds {MAX_LABEL_CHARS} characters")
        return value


BoardOperation = Annotated[Union[WriteOperation, DrawOperation], Field(discriminator="tool")]


# ---------------------------------------------------------------------------
# segments + roadmap
# ---------------------------------------------------------------------------


class LessonSegment(TeachingModel):
    """One progressive teaching step: speech + board intentions together."""

    id: IdStr
    lesson_id: IdStr
    sequence: int = Field(ge=1)
    teaching_goal: str = Field(min_length=1, max_length=MAX_GOAL_CHARS)
    speech: SpeechSpec
    board_operations: list[BoardOperation] = Field(
        default_factory=list, max_length=MAX_OPERATIONS_PER_SEGMENT
    )
    anchors: list[Anchor] = Field(default_factory=list, max_length=MAX_ANCHORS_PER_SEGMENT)
    completion_policy: CompletionPolicy = "speech_and_required_board_ops"
    speculative: bool = False
    context_hash: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _cross_references(self) -> "LessonSegment":
        op_ids = [op.operation_id for op in self.board_operations]
        if len(set(op_ids)) != len(op_ids):
            raise ValueError("board operation ids must be unique within a segment")
        drawings = [op for op in self.board_operations if op.tool == "draw"]
        if len(drawings) > MAX_DRAWINGS_PER_SEGMENT:
            raise ValueError(f"at most {MAX_DRAWINGS_PER_SEGMENT} drawings per segment")
        anchor_ids = [anchor.anchor_id for anchor in self.anchors]
        if len(set(anchor_ids)) != len(anchor_ids):
            raise ValueError("anchor ids must be unique within a segment")
        known_ops = set(op_ids)
        known_anchors = set(anchor_ids)
        for anchor in self.anchors:
            unknown = set(anchor.operation_ids) - known_ops
            if unknown:
                raise ValueError(
                    f"anchor {anchor.anchor_id!r} references unknown operations {sorted(unknown)}"
                )
        for op in self.board_operations:
            if isinstance(op, WriteOperation) and op.trigger.type == "speech_anchor":
                if op.trigger.anchor_id not in known_anchors:
                    raise ValueError(
                        f"write operation {op.operation_id!r} references unknown anchor "
                        f"{op.trigger.anchor_id!r}"
                    )
        return self


class RoadmapSection(TeachingModel):
    id: IdStr
    title: str = Field(min_length=1, max_length=300)
    objectives: list[str] = Field(default_factory=list, max_length=MAX_ROADMAP_OBJECTIVES)
    estimated_minutes: int = Field(default=5, ge=1, le=120)


class LessonRoadmap(TeachingModel):
    id: IdStr
    lesson_id: IdStr
    topic: str = Field(min_length=1, max_length=500)
    learning_level: str = Field(default="high_school", max_length=32)
    sections: list[RoadmapSection] = Field(min_length=1, max_length=MAX_ROADMAP_SECTIONS)
    version: int = Field(default=1, ge=1)

    @field_validator("sections")
    @classmethod
    def _unique_section_ids(cls, value: list[RoadmapSection]) -> list[RoadmapSection]:
        ids = [section.id for section in value]
        if len(set(ids)) != len(ids):
            raise ValueError("roadmap section ids must be unique")
        return value


class SegmentBatch(TeachingModel):
    """Structured output of one segment-generation request."""

    segment: LessonSegment
    speculative_segments: list[LessonSegment] = Field(
        default_factory=list, max_length=MAX_SPECULATIVE_SEGMENTS
    )

    @model_validator(mode="after")
    def _speculative_ordering(self) -> "SegmentBatch":
        expected = self.segment.sequence
        for offset, segment in enumerate(self.speculative_segments, start=1):
            if segment.sequence != expected + offset:
                raise ValueError("speculative segments must follow the current sequence")
            if not segment.speculative:
                raise ValueError("speculative segments must be marked speculative")
        return self


class SpokenAnswer(TeachingModel):
    """Fast interruption reply: speech first, optional board follow-up.

    ``requires_board_action`` tells the orchestrator whether a full teaching
    segment (WRITE/DRAW) should be generated after the spoken answer.
    """

    answer: str = Field(min_length=1, max_length=1500)
    requires_board_action: bool = False
    board_request: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _board_request_when_needed(self) -> "SpokenAnswer":
        if self.requires_board_action and not (self.board_request or "").strip():
            raise ValueError("board_request is required when requires_board_action is true")
        return self


# ---------------------------------------------------------------------------
# session cursor + interruption stack
# ---------------------------------------------------------------------------


SessionPhase = Literal[
    "PLANNING",
    "SPEAKING",
    "LISTENING",
    "INTERRUPTING",
    "ANSWERING",
    "RESUMING",
    "PAUSED",
    "COMPLETED",
    "RECOVERING",
]


class LessonCursor(TeachingModel):
    roadmap_section_index: int = Field(default=0, ge=0)
    segment_sequence: int = Field(default=0, ge=0)
    phase: SessionPhase = "PLANNING"
    resume_after_segment_id: IdStr | None = None
    pending_question: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS)


class InterruptionFrame(TeachingModel):
    """One saved question/lesson position on the interruption stack."""

    id: IdStr
    lesson_id: IdStr
    depth: int = Field(ge=1, le=32)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    answer_segment_id: IdStr | None = None
    cursor: LessonCursor
    resumed: bool = False


class BoardAcknowledgement(TeachingModel):
    operation_id: IdStr
    event_id: IdStr
    sequence: int = Field(ge=0)
    status: Literal["rendered", "failed"]
    error: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------------------
# drawing request / result contracts
# ---------------------------------------------------------------------------


class BoardContext(TeachingModel):
    existing_objects: list[dict[str, Any]] = Field(default_factory=list, max_length=64)
    available_region: dict[str, float] = Field(default_factory=dict)
    page_id: IdStr | None = None

    @field_validator("available_region")
    @classmethod
    def _region_keys(cls, value: dict[str, float]) -> dict[str, float]:
        unknown = set(value) - {"x", "y", "w", "h"}
        if unknown:
            raise ValueError(f"available_region has unknown keys {sorted(unknown)}")
        return value


class DrawingRequest(TeachingModel):
    drawing_id: IdStr
    lesson_id: IdStr
    segment_id: IdStr
    concept: str = Field(min_length=1, max_length=200)
    drawing_instruction: str = Field(min_length=1, max_length=1000)
    visual_style: VisualStyle = "educational_freehand"
    complexity: Complexity = "medium"
    labels: list[str] = Field(default_factory=list, max_length=MAX_LABELS)
    board_context: BoardContext = Field(default_factory=BoardContext)
    output_format: Literal["svg"] = "svg"


class DrawingResult(TeachingModel):
    drawing_id: IdStr
    svg_content: str = Field(min_length=1)
    view_box: str = Field(default="0 0 800 500", max_length=64)
    element_count: int = Field(default=0, ge=0)
    content_hash: str = Field(min_length=8, max_length=64)
    attempts: int = Field(default=1, ge=1)
    cached: bool = False


__all__ = [
    "Anchor",
    "BoardAcknowledgement",
    "BoardContext",
    "BoardOperation",
    "CompletionPolicy",
    "Complexity",
    "ContentType",
    "DrawOperation",
    "DrawingRequest",
    "DrawingResult",
    "IdStr",
    "InterruptionFrame",
    "LessonCursor",
    "LessonRoadmap",
    "LessonSegment",
    "MAX_ANCHORS_PER_SEGMENT",
    "MAX_DRAWINGS_PER_SEGMENT",
    "MAX_LABELS",
    "MAX_LATEX_CHARS",
    "MAX_OPERATIONS_PER_SEGMENT",
    "MAX_QUESTION_CHARS",
    "MAX_ROADMAP_SECTIONS",
    "MAX_SPEECH_CHARS",
    "MAX_SPECULATIVE_SEGMENTS",
    "MAX_WRITE_CONTENT_CHARS",
    "Placement",
    "PreferredRegion",
    "RoadmapSection",
    "SCHEMA_VERSION",
    "SegmentBatch",
    "SessionPhase",
    "SpeechSpec",
    "SpokenAnswer",
    "TableColumn",
    "TableData",
    "TableCell",
    "TableRow",
    "VisualStyle",
    "WriteOperation",
    "WriteStyle",
    "WriteTrigger",
]
