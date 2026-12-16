"""Progressive LessonSegment generation with strict normalization.

The model proposes; the backend owns identity and ordering.  Every generated
segment is normalized before validation:

* ``lesson_id``, ``sequence``, segment/operation/anchor ids are assigned
  server-side (model ids are treated as local references and remapped);
* DRAW operations may never carry SVG or primitive drawing instructions;
* anchors may only reference operations that exist in the same segment;
* speculative segments are explicitly marked and tagged with the context hash
  that produced them, so stale speculation can be discarded.

Only the current segment is required; up to two speculative future segments are
optional and always cancellable.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.teaching.contracts import (
    MAX_OPERATIONS_PER_SEGMENT,
    LessonCursor,
    LessonRoadmap,
    LessonSegment,
    SegmentBatch,
    SpokenAnswer,
)
from app.teaching.errors import ContractValidationError, ProviderError
from app.teaching.prompts import (
    ANSWER_SYSTEM_PROMPT,
    FAST_ANSWER_SYSTEM_PROMPT,
    SEGMENT_SCHEMA,
    SEGMENT_SYSTEM_PROMPT,
    SPOKEN_ANSWER_SCHEMA,
    segment_user_prompt,
)
from app.teaching.providers import ModelRequest, TeachingModelProvider

logger = logging.getLogger(__name__)

MAX_SEGMENT_ATTEMPTS = 2


@dataclass
class GenerationMetrics:
    """Per-session segment generation accounting (cost instrumentation)."""

    requests: int = 0
    segments_generated: int = 0
    speculative_generated: int = 0
    validation_failures: int = 0
    fast_answers: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "requests": self.requests,
            "segments_generated": self.segments_generated,
            "speculative_generated": self.speculative_generated,
            "validation_failures": self.validation_failures,
            "fast_answers": self.fast_answers,
        }


@dataclass(frozen=True)
class SegmentContext:
    lesson_id: str
    roadmap: LessonRoadmap
    cursor: LessonCursor
    next_sequence: int
    recent_segments: list[dict[str, Any]] = field(default_factory=list)
    board_summary: list[dict[str, Any]] = field(default_factory=list)
    student_question: str | None = None
    speculative_count: int = 0

    def context_hash(self) -> str:
        """Fingerprint of everything that makes speculation valid."""
        material = {
            "roadmap": self.roadmap.id,
            "section": self.cursor.roadmap_section_index,
            "question": (self.student_question or "").strip().lower(),
            "goal": self.roadmap.sections[
                min(self.cursor.roadmap_section_index, len(self.roadmap.sections) - 1)
            ].title,
        }
        encoded = json.dumps(material, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


def _normalize_speech(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        return {"text": raw, "language": "en", "delivery_hints": {}}
    if not isinstance(raw, dict):
        raise ContractValidationError("segment.speech must be an object or string")
    hints = raw.get("delivery_hints") or {}
    if not isinstance(hints, dict):
        hints = {}
    clean_hints = {
        str(key): value
        for key, value in hints.items()
        if isinstance(value, (str, int, float, bool))
    }
    return {
        "text": str(raw.get("text") or "").strip(),
        "language": str(raw.get("language") or "en")[:16],
        "delivery_hints": clean_hints,
    }


_ALLOWED_REGIONS = frozenset({"auto", "top", "center", "left", "right", "bottom"})
_CONTENT_TYPES = frozenset(
    {
        "heading", "subheading", "definition", "explanation", "bullet_list",
        "numbered_steps", "equation", "chemical_equation", "formula",
        "variables", "derivation", "example", "table", "note", "label",
    }
)
_WRITE_FORMATS = frozenset({"plain", "markdown", "latex", "table"})
_EMPHASIS = frozenset({"normal", "strong", "subtle"})
_ALIGNMENTS = frozenset({"left", "center", "right"})


def _normalize_region(value: Any) -> str:
    region = str(value or "auto").strip().lower()
    return region if region in _ALLOWED_REGIONS else "auto"


def _normalize_write_fields(data: dict[str, Any]) -> None:
    """Coerce advisory style/placement fields; content itself stays strict."""
    content_type = str(data.get("content_type") or "explanation").strip().lower()
    if content_type not in _CONTENT_TYPES:
        content_type = "explanation"
    data["content_type"] = content_type

    fmt = str(data.get("format") or "plain").strip().lower()
    if fmt not in _WRITE_FORMATS:
        fmt = "plain"
    if content_type == "table":
        fmt = "table"
    elif content_type in {"equation", "chemical_equation", "formula", "derivation"} and fmt not in {"latex", "plain"}:
        fmt = "plain"
    data["format"] = fmt

    style = data.get("style") if isinstance(data.get("style"), dict) else {}
    try:
        font_size = int(style.get("font_size", 28))
    except (TypeError, ValueError):
        font_size = 28
    emphasis = str(style.get("emphasis") or "normal").lower()
    alignment = str(style.get("alignment") or "left").lower()
    data["style"] = {
        "font_size": min(96, max(12, font_size)),
        "emphasis": emphasis if emphasis in _EMPHASIS else "normal",
        "alignment": alignment if alignment in _ALIGNMENTS else "left",
        "color_role": str(style["color_role"])[:32] if style.get("color_role") else None,
    }

    placement = data.get("placement") if isinstance(data.get("placement"), dict) else {}
    data["placement"] = {
        "preferred_region": _normalize_region(placement.get("preferred_region")),
        "page_id": placement.get("page_id"),
    }

    trigger = data.get("trigger") if isinstance(data.get("trigger"), dict) else {}
    trigger_type = str(trigger.get("type") or "immediate").lower()
    data["trigger"] = {
        "type": trigger_type if trigger_type in {"immediate", "speech_anchor"} else "immediate",
        "anchor_id": trigger.get("anchor_id"),
    }


def _normalize_operation(raw: Any, index: int) -> tuple[dict[str, Any], str | None, str]:
    if not isinstance(raw, dict):
        raise ContractValidationError(f"board operation {index} must be an object")
    tool = str(raw.get("tool") or "").strip().lower()
    if tool not in {"write", "draw"}:
        raise ContractValidationError(
            f"board operation {index} uses unsupported tool {tool!r}; only write and draw exist"
        )
    local_id = str(raw.get("operation_id") or raw.get("id") or f"op{index + 1}")
    data = {key: value for key, value in raw.items() if key not in {"id"}}
    data["tool"] = tool
    data["operation_id"] = _new_id("op")
    if tool == "draw":
        for forbidden in ("svg", "svg_content", "svg_tags", "path", "points", "commands", "code"):
            if forbidden in data:
                raise ContractValidationError(
                    f"DRAW operation {local_id!r} must not contain {forbidden!r}; "
                    "the drawing service generates SVG from concept + instruction only"
                )
        data["visual_style"] = "educational_freehand"
        complexity = str(data.get("complexity") or "medium").lower()
        data["complexity"] = complexity if complexity in {"simple", "medium", "detailed"} else "medium"
        labels = data.get("labels")
        data["labels"] = [str(label)[:80] for label in labels][:12] if isinstance(labels, list) else []
        data["preferred_region"] = _normalize_region(data.get("preferred_region"))
    else:
        _normalize_write_fields(data)
    return data, local_id, tool


def normalize_segment(
    raw: dict[str, Any],
    *,
    lesson_id: str,
    sequence: int,
    speculative: bool,
    context_hash: str,
) -> LessonSegment:
    """Coerce one model segment into the trusted contract."""
    if not isinstance(raw, dict):
        raise ContractValidationError("segment must be a JSON object")
    speech = _normalize_speech(raw.get("speech"))
    if not speech["text"]:
        raise ContractValidationError("segment.speech.text must not be empty")

    operations_raw = raw.get("board_operations") or []
    if not isinstance(operations_raw, list):
        raise ContractValidationError("segment.board_operations must be a list")
    if len(operations_raw) > MAX_OPERATIONS_PER_SEGMENT:
        raise ContractValidationError(
            f"segment has {len(operations_raw)} board operations; maximum is "
            f"{MAX_OPERATIONS_PER_SEGMENT}"
        )

    operations: list[dict[str, Any]] = []
    id_map: dict[str, str] = {}
    seen_draws: set[str] = set()
    for index, item in enumerate(operations_raw):
        data, local_id, tool = _normalize_operation(item, index)
        if tool == "draw":
            concept_key = str(data.get("concept") or "").strip().lower()
            if concept_key and concept_key in seen_draws:
                # The same illustration twice in one segment is never useful.
                continue
            seen_draws.add(concept_key)
        id_map[local_id] = data["operation_id"]
        operations.append(data)

    anchors_raw = raw.get("anchors") or []
    anchors: list[dict[str, Any]] = []
    anchor_id_map: dict[str, str] = {}
    if isinstance(anchors_raw, list):
        for index, item in enumerate(anchors_raw):
            if not isinstance(item, dict):
                continue
            local_anchor_id = str(item.get("anchor_id") or item.get("id") or f"a{index + 1}")
            operation_ids = [
                id_map[str(op_id)]
                for op_id in (item.get("operation_ids") or [])
                if str(op_id) in id_map
            ]
            phrase = str(item.get("phrase") or "").strip()
            if not phrase or not operation_ids:
                continue
            anchor_id = _new_id("anc")
            anchor_id_map[local_anchor_id] = anchor_id
            anchors.append(
                {
                    "anchor_id": anchor_id,
                    "phrase": phrase[:160],
                    "operation_ids": operation_ids,
                    "mode": "sequence" if item.get("mode") == "sequence" else "phrase",
                }
            )

    # Write triggers may reference anchors; unknown anchors degrade to immediate
    # rather than losing the board content.
    for operation in operations:
        if operation["tool"] != "write":
            continue
        trigger = operation.get("trigger")
        if isinstance(trigger, dict) and trigger.get("type") == "speech_anchor":
            mapped = anchor_id_map.get(str(trigger.get("anchor_id") or ""))
            if mapped:
                operation["trigger"] = {"type": "speech_anchor", "anchor_id": mapped}
            else:
                operation["trigger"] = {"type": "immediate"}

    completion_policy = str(
        raw.get("completion_policy") or "speech_and_required_board_ops"
    ).strip().lower()
    if completion_policy not in {
        "speech_and_required_board_ops",
        "speech_only",
        "board_ops_only",
        "manual",
    }:
        completion_policy = "speech_and_required_board_ops"
    if completion_policy == "manual":
        # The teaching model may never park the lesson: manual completion is
        # an explicit operator mode, not something a generated segment can pick.
        completion_policy = "speech_and_required_board_ops"
    candidate = {
        "id": _new_id("seg"),
        "lesson_id": lesson_id,
        "sequence": sequence,
        "teaching_goal": str(raw.get("teaching_goal") or "").strip()[:300]
        or speech["text"][:120],
        "speech": speech,
        "board_operations": operations,
        "anchors": anchors,
        "completion_policy": completion_policy,
        "speculative": speculative,
        "context_hash": context_hash,
    }
    try:
        return LessonSegment.model_validate(candidate)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        location = ".".join(str(part) for part in first.get("loc", ()))
        raise ContractValidationError(
            f"invalid segment at {location or 'segment'}: {first.get('msg', 'validation failed')}"
        ) from None


class LessonSegmentGenerator:
    """Generates the current segment plus bounded speculative follow-ups."""

    def __init__(
        self,
        provider: TeachingModelProvider,
        *,
        speculative_segments: int = 2,
        max_attempts: int = MAX_SEGMENT_ATTEMPTS,
    ) -> None:
        self.provider = provider
        self.speculative_segments = max(0, min(2, int(speculative_segments)))
        self.max_attempts = max(1, int(max_attempts))
        self.metrics = GenerationMetrics()

    async def generate(self, context: SegmentContext) -> SegmentBatch:
        context_hash = context.context_hash()
        system_prompt = ANSWER_SYSTEM_PROMPT if context.student_question else SEGMENT_SYSTEM_PROMPT
        feedback = ""
        last_error: str = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            try:
                self.metrics.requests += 1
                response = await self.provider.complete(
                    ModelRequest(
                        purpose="answer" if context.student_question else "teaching",
                        system_prompt=system_prompt,
                        user_prompt=segment_user_prompt(
                            lesson_id=context.lesson_id,
                            roadmap=context.roadmap,
                            cursor=context.cursor,
                            recent_segments=context.recent_segments,
                            board_summary=context.board_summary,
                            student_question=context.student_question,
                            next_sequence=context.next_sequence,
                            speculative_count=min(
                                self.speculative_segments, context.speculative_count
                            ),
                        )
                        + "\n\nReturn ONE JSON object with this shape:\n"
                        + json.dumps(SEGMENT_SCHEMA, ensure_ascii=False)
                        + feedback,
                        schema_name="lesson_segment_batch",
                        json_schema=SEGMENT_SCHEMA,
                        temperature=0.5 if context.student_question else 0.4,
                        max_tokens=4096,
                    )
                )
                batch = self._normalize_batch(response.content, context, context_hash)
                self.metrics.segments_generated += 1
                self.metrics.speculative_generated += len(batch.speculative_segments)
                logger.info(
                    "segment.ready lesson=%s seq=%s ops=%s speculative=%s attempt=%s",
                    context.lesson_id,
                    batch.segment.sequence,
                    len(batch.segment.board_operations),
                    len(batch.speculative_segments),
                    attempt,
                )
                return batch
            except (ContractValidationError, ProviderError) as exc:
                self.metrics.validation_failures += 1
                last_error = exc.message
                feedback = (
                    "\n\nYour previous segment was rejected: "
                    f"{last_error[:400]}. Return corrected JSON."
                )
                logger.info(
                    "segment.invalid lesson=%s attempt=%s error=%s",
                    context.lesson_id,
                    attempt,
                    last_error[:200],
                )
        raise ContractValidationError(
            f"segment generation failed after {self.max_attempts} attempts: {last_error}"
        )

    async def generate_spoken_answer(self, context: SegmentContext) -> SpokenAnswer:
        """Fast interruption reply: one short model call, no segment/board work.

        The answer is spoken immediately by the orchestrator; board work (if
        requested) is a separate follow-up segment so audio never waits for it.
        """
        base_prompt = segment_user_prompt(
            lesson_id=context.lesson_id,
            roadmap=context.roadmap,
            cursor=context.cursor,
            recent_segments=context.recent_segments,
            board_summary=context.board_summary,
            student_question=context.student_question,
            next_sequence=context.next_sequence,
            speculative_count=0,
        )
        feedback = ""
        last_error = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            self.metrics.requests += 1
            try:
                response = await self.provider.complete(
                    ModelRequest(
                        purpose="answer",
                        system_prompt=FAST_ANSWER_SYSTEM_PROMPT,
                        user_prompt=(
                            base_prompt
                            + "\n\nAnswer the student now. Return JSON with this shape:\n"
                            + json.dumps(SPOKEN_ANSWER_SCHEMA)
                            + feedback
                        ),
                        schema_name="spoken_answer",
                        json_schema=SPOKEN_ANSWER_SCHEMA,
                        temperature=0.4,
                        max_tokens=700,
                    )
                )
                raw = response.content or {}
                answer = str(raw.get("answer") or raw.get("text") or "").strip()
                if not answer:
                    raise ContractValidationError("spoken answer was empty")
                requires_board = raw.get("requires_board_action") is True
                if requires_board:
                    board_request = str(raw.get("board_request") or "").strip() or answer
                else:
                    board_request = None
                spoken = SpokenAnswer(
                    answer=answer[:1500],
                    requires_board_action=requires_board,
                    board_request=board_request[:500] if board_request else None,
                )
                self.metrics.fast_answers += 1
                logger.info(
                    "spoken_answer.ready lesson=%s chars=%d requires_board=%s attempt=%s",
                    context.lesson_id,
                    len(spoken.answer),
                    spoken.requires_board_action,
                    attempt,
                )
                return spoken
            except (ContractValidationError, ProviderError) as exc:
                last_error = exc.message
                self.metrics.validation_failures += 1
                feedback = (
                    "\n\nYour previous reply was rejected: "
                    f"{last_error[:300]}. Return corrected JSON."
                )
        raise ContractValidationError(
            f"spoken answer generation failed after {self.max_attempts} attempts: {last_error}"
        )

    def _normalize_batch(
        self, raw: dict[str, Any], context: SegmentContext, context_hash: str
    ) -> SegmentBatch:
        segment_raw = raw.get("segment") if isinstance(raw.get("segment"), dict) else raw
        segment = normalize_segment(
            segment_raw,
            lesson_id=context.lesson_id,
            sequence=context.next_sequence,
            speculative=False,
            context_hash=context_hash,
        )
        speculative: list[LessonSegment] = []
        raw_speculative = raw.get("speculative_segments") or []
        if isinstance(raw_speculative, list):
            for offset, item in enumerate(
                raw_speculative[: min(self.speculative_segments, context.speculative_count)],
                start=1,
            ):
                try:
                    speculative.append(
                        normalize_segment(
                            item,
                            lesson_id=context.lesson_id,
                            sequence=context.next_sequence + offset,
                            speculative=True,
                            context_hash=context_hash,
                        )
                    )
                except ContractValidationError as exc:
                    # A bad speculative segment is never worth failing the
                    # current one: drop it and keep teaching.
                    logger.info(
                        "segment.speculative_dropped lesson=%s error=%s",
                        context.lesson_id,
                        exc.message[:200],
                    )
        return SegmentBatch(segment=segment, speculative_segments=speculative)

    @staticmethod
    def is_speculation_valid(segment: LessonSegment, context_hash: str) -> bool:
        return segment.speculative and segment.context_hash == context_hash


__all__ = [
    "GenerationMetrics",
    "LessonSegmentGenerator",
    "MAX_SEGMENT_ATTEMPTS",
    "SegmentContext",
    "normalize_segment",
]
