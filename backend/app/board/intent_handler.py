"""BoardIntentHandler: visual intent -> generative drawing plan -> board event.

Pipeline (Phase 4 — generative AI drawing engine):

  board_intent tool call
    -> validate params
    -> collect compact board summary + recent transcript + lesson state
    -> ask Qwen3.7-Flash for a complete generative drawing plan
       (structured vector drawing instructions, no templates)
    -> validate the plan against the drawing protocol (strict schema,
       bounded geometry, stage/layer references)
    -> on validation failure: ONE bounded correction retry, then fail safely
    -> fit the plan into the requested board region (uniform scale+translate)
    -> append a single ``draw_plan`` board event via BoardService
    -> register transcript triggers and focus targets
    -> return a valid tool result

The realtime model keeps sending lightweight visual intents; the detailed
drawing generation happens asynchronously here so the tutor never waits for
the finished illustration before continuing to speak.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Mapping

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import layout
from app.board.palette import sanitize_illustration_color
from app.board.drawing_protocol import (
    DrawingPlanError,
    MAX_ELEMENTS,
    MAX_PATH_SEGMENTS,
    MAX_POINTS,
    MAX_STAGES,
    MAX_TEXT_LENGTH,
    MIN_DURATION_MS,
    parse_drawing_plan,
    plan_element_bounds,
    plan_total_duration_ms,
)
from app.board.registry import ToolRegistry
from app.board.service import (
    EVENT_CLEAR,
    EVENT_SVG_ILLUSTRATION,
    BoardEventRecord,
    BoardService,
    BoardValidationError,
    active_elements,
)
from app.board.svg_sanitizer import sanitize_svg
from app.config import get_settings
from app.db.constants import BoardEventSource
from app.db.models import Lesson, LessonBoardEvent, LessonCheckpoint, LessonPlan, LessonTranscriptEntry
from app.realtime.transcript_triggers import (
    DEFAULT_COOLDOWN_MS,
    SUPPORTED_TRIGGER_ACTIONS,
    TranscriptTriggerSystem,
)

logger = logging.getLogger(__name__)

# Hard caps to keep the text-model context compact (latency + token control).
MAX_BOARD_SUMMARY_ELEMENTS = 40
MAX_TRANSCRIPT_TURNS = 12
MAX_TRANSCRIPT_CHARS = 3000
MODEL_TIMEOUT_SECONDS = 90.0
#: Validation-failure retries per intent (bounded: never loops on bad output).
MAX_VALIDATION_RETRIES = 1
# SVG illustrations stay on a perceived-latency path: a successful response is
# a single model call; a truncated/invalid SVG gets at most one bounded repair.
SVG_VALIDATION_RETRIES = 1
SVG_MODEL_TIMEOUT_SECONDS = 12.0
SVG_MAX_TOKENS = 1200

# One complete illustration per request: the director produces the whole plan
# in a single response. Generation runs in a background task owned by the realtime
# hub, so it never delays the tutor's speech. There are no incremental batches
# and no staged reveals.
# Reserved region size (normalized) chosen before generation so the board can
# reserve space + show the waiting pen immediately.
RESERVED_DRAWING_WIDTH = 0.52
RESERVED_DRAWING_HEIGHT = 0.36
# Transient progressive-drawing lifecycle signals (not persisted board events).
EVENT_DRAWING_REQUESTED = "drawing_requested"
EVENT_DRAWING_FAILED = "drawing_failed"
EVENT_DRAWING_CANCELLED = "drawing_cancelled"

FOCUS_VALUES = {"none", "new_content", "region"}
REGION_HINTS = {"left", "right", "top", "bottom", "center", "bottom_left", "bottom_right"}


def _semantic_key(value: Any) -> str:
    return " ".join(str(value or "").split()).casefold()


def _intent_key(value: Any) -> str:
    return _semantic_key(re.sub(r"[^\w\s]", " ", str(value or "")))


def duplicate_plan_result(document: Mapping[str, Any] | None, intent: Any) -> dict[str, Any] | None:
    """Return an acknowledgement for an already-present logical visual."""
    intent_key = _intent_key(intent)
    if not intent_key or not document:
        return None
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        if element.get("type") != "draw_plan":
            continue
        payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
        context = payload.get("context") if isinstance(payload.get("context"), Mapping) else {}
        if _intent_key(context.get("intent")) != intent_key:
            continue
        return {
            "ok": True,
            "duplicate": True,
            "message": "visual intent already on the board; skipped duplicate draw",
            "sequence": element.get("created_sequence"),
            "element_id": element.get("element_id"),
        }
    return None

_KNINDS_LINE = "line | polyline | polygon | rectangle | ellipse | arc | quad_bezier | cubic_bezier | path | text | arrow"

_SYSTEM_PROMPT = (
    "You are the Generative Illustration Engine of a live tutoring blackboard. "
    "You invent ONE complete, detailed educational illustration for the exact "
    "concept being taught. There are no templates and no predefined diagram "
    "library: decide yourself which structures the concept needs, how they "
    "relate, their proportions, positions, strokes, shading, labels and "
    "annotations, and express everything as structured vector drawing "
    "instructions.\n"
    "Output STRICT JSON only (no markdown fences, no commentary) with keys: "
    "protocol, version, title, elements. Return the WHOLE illustration in one "
    "response - never batches, never partial plans.\n"
    f"- elements: 12..30 objects. Each has: id (short unique slug), kind "
    f"({_KNINDS_LINE}), geometry (object per kind), optional style "
    "{stroke_color, stroke_width (0.2..4), stroke_opacity, fill_color, "
    "fill_opacity, line_cap, line_join, dash[]}, layer (0..5, back to front), "
    "and optional animation.\n"
    "Geometry per kind: line/arrow {start:{x,y}, end:{x,y}[, curve:-1..1]}; "
    "polyline/polygon {points:[{x,y}...], closed:bool, smooth:bool}; rectangle "
    "{position:{x,y}, size:{w,h}, corner_radius?}; ellipse {center:{x,y}, rx, ry}; "
    "arc {center:{x,y}, rx, ry, start_angle, sweep_angle}; quad_bezier {start, "
    "control, end}; cubic_bezier {start, c1, c2, end}; path {segments:[{op:move|"
    "line|quad|cubic|arc|close, point/control/c1/c2/center/rx/ry/start_angle/"
    "sweep_angle...}]}; text {text, position:{x,y}, align, font_scale?}.\n"
    "- animation: OPTIONAL object {kind: 'flow'|'translate'|'rotate'|'pulse', "
    "amplitude: 0.05..0.35, period_ms: 1200..8000, phase_ms: 0..8000}. Use it "
    "only for a component whose meaning genuinely benefits: a moving arrow "
    "showing direction or signal flow ('flow'), a slowly rotating part, a "
    "gently translating component, or a soft pulse emphasising a key element. "
    "Most elements need no animation at all. Never use animation to hide or "
    "delay information: every element is visible and complete immediately.\n"
    "- No stages, no cues, no reveal triggers, no sequential appearance. Every "
    "element is drawn at once and remains visible; do not use 'stage' or "
    "'duration_ms' to stagger a reveal. Use layers only for correct occlusion "
    "(background first, annotations last).\n"
    "- Accuracy: real proportions and relationships; include labelled arrows "
    "for direction and causality, leader lines for crowded labels, annotations "
    "for quantities and short equations written as plain text (for example "
    "'F = ma', 'E = mc^2', 'a^2 + b^2 = c^2'). Anatomy must match the named "
    "structure; no decorative or invented parts.\n"
    "Use ONLY the element kinds listed above. NEVER use kind 'circle'; draw a "
    "circle as an ellipse with rx == ry. Every style.stroke_width must be a "
    "number between 0.2 and 4.0; never use 0 or values below 0.2.\n"
    "All coordinates are normalized to the available board region given in the "
    "context (region rect). Keep a generous inner margin so nothing is clipped "
    "on a phone. Use organic paths, quadratic/cubic curves, arcs and irregular "
    "outlines for biological/organic structures; use hatching as several short "
    "parallel path strokes for shading; keep fills translucent "
    "(opacity <= 0.35) but visibly colourful. Use BRIGHT illustration colours "
    "ONLY: cyan #00D9FF, blue #2979FF, violet #B388FF, coral #FF5252, "
    "yellow #FFD740, lime #76FF03, orange #FF9100, pink #FF80AB, teal #1DE9B6. "
    "Never use black, near-black, gray, charcoal, dark blue/green or off-white "
    "for any illustration (the board is black). Use at least two clearly "
    "distinguishable complementary roles per illustration and give labels a "
    "bright colour distinct from the shape they name. Any other colour is "
    "sanitized to this palette. Every kind=text element must be ONE short line "
    "(1-8 words, no newlines, no full sentences): a precise label, annotation "
    "or short equation. Place labels next to the feature they name.\n"
    "Avoid overcrowding: prefer a clear, well-spaced illustration over cramming "
    "in every detail. Text must stay large enough to read on a narrow phone "
    "screen; use font_scale >= 1 for important labels and never overlap text "
    "with dense strokes. Rules: draw something original that matches the "
    "requested concept; do not copy generic placeholder diagrams; order "
    "elements back-to-front by layer; no executable code, no SVG, no HTML."
)

_PLAN_SCHEMA_HINT = {
    "protocol": "clasrum.drawing",
    "version": 1,
    "title": "short title of the illustration",
    "elements": [
        {
            "id": "unique_element_id",
            "kind": _KNINDS_LINE,
            "geometry": {"...": "per kind, see system prompt"},
            "style": {
                "stroke_color": "cyan|blue|violet|coral|yellow|lime|orange|pink|teal",
                "stroke_width": 2.0,
                "stroke_opacity": 0.9,
                "fill_color": "bright palette role (translucent)",
                "fill_opacity": 0.2,
                "line_cap": "round",
                "line_join": "round",
                "dash": [],
            },
            "layer": 0,
            "animation": {"kind": "flow", "amplitude": 0.15, "period_ms": 2400, "phase_ms": 0}
        }
    ],
    "complete": True,
    "note": "One complete illustration in one response; all elements visible immediately."
}


class IntentHandlingError(Exception):
    """Controlled failure that becomes a tool error (never crashes the session)."""

    def __init__(self, message: str, *, code: str = "intent_failed", retryable: bool = True) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.retryable = retryable

    def to_tool_result(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message, "retryable": self.retryable}


@dataclass
class IntentContext:
    board_summary: list[dict[str, Any]]
    lesson_state: dict[str, Any]
    transcript: list[dict[str, str]]
    intent: str
    focus: str
    region_hint: str | None


@dataclass(frozen=True)
class VisualReservation:
    """Fast, validated reservation produced before text-model generation.

    The realtime hub sends an immediate acknowledgement for the drawing tool
    and then runs generation in the background from this reservation.
    """

    request_id: str
    intent: str
    context: IntentContext
    region: tuple[float, float, float, float]
    context_payload: dict[str, Any]
    source: str
    animate: bool
    format: str = "vector"
    # Model-authored drawing plan (clasrum.drawing v1), already validated by
    # the caller. When set (format="plan"), generation skips the Board
    # Director LLM entirely and publishes this plan immediately.
    authored_plan: dict[str, Any] | None = None


def _clean_text(value: Any, limit: int = 400) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _element_label(element: Mapping[str, Any]) -> str:
    payload = element.get("payload") or {}
    for key in ("text", "label", "term", "title", "latex", "expression"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return _clean_text(val, 120)
    items = payload.get("items")
    if isinstance(items, list) and items:
        return _clean_text("; ".join(str(i) for i in items[:4]), 120)
    return ""


def summarize_board(document: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Compact summary of live elements for the text model."""
    if not document:
        return []
    summary: list[dict[str, Any]] = []
    for element in active_elements(dict(document))[:MAX_BOARD_SUMMARY_ELEMENTS]:
        pos = element.get("position") or {}
        size = element.get("size") or {}
        item: dict[str, Any] = {
            "id": element.get("element_id"),
            "type": element.get("type"),
            "label": _element_label(element),
        }
        if isinstance(pos, dict) and "x" in pos and "y" in pos:
            item["pos"] = {"x": round(float(pos["x"]), 3), "y": round(float(pos["y"]), 3)}
        if isinstance(size, dict) and "w" in size and "h" in size:
            item["size"] = {"w": round(float(size["w"]), 3), "h": round(float(size["h"]), 3)}
        payload = element.get("payload") or {}
        # Lightweight relationship hints.
        rels: dict[str, Any] = {}
        if payload.get("coordinate_system_id"):
            rels["coordinate_system_id"] = payload["coordinate_system_id"]
        if payload.get("target_ids"):
            rels["target_ids"] = payload["target_ids"]
        if rels:
            item["relations"] = rels
        summary.append(item)
    return summary


async def fetch_recent_transcript(db: AsyncSession, lesson_id: str) -> list[dict[str, str]]:
    rows = (
        await db.execute(
            select(LessonTranscriptEntry)
            .where(LessonTranscriptEntry.lesson_id == lesson_id)
            .order_by(LessonTranscriptEntry.sequence.desc())
            .limit(MAX_TRANSCRIPT_TURNS)
        )
    ).scalars().all()
    turns: list[dict[str, str]] = []
    total = 0
    for row in reversed(rows):
        text = _clean_text(row.text, 600)
        if not text:
            continue
        if total + len(text) > MAX_TRANSCRIPT_CHARS:
            break
        turns.append({"speaker": row.speaker, "text": text})
        total += len(text)
    return turns


async def fetch_lesson_context(db: AsyncSession, lesson_id: str) -> dict[str, Any]:
    """Topic/concept/progress from lesson row, plan and checkpoint resume index."""
    ctx: dict[str, Any] = {}
    lesson = await db.get(Lesson, lesson_id)
    if lesson is not None:
        ctx["topic"] = lesson.topic
        ctx["subject"] = lesson.subject
        ctx["current_concept"] = lesson.current_concept
        ctx["progress"] = lesson.progress
        ctx["status"] = lesson.status
        meta = lesson.session_metadata or {}
        if isinstance(meta, dict) and meta.get("current_concept_title"):
            ctx["current_concept_title"] = meta.get("current_concept_title")
    plan_row = (
        await db.execute(select(LessonPlan).where(LessonPlan.lesson_id == lesson_id))
    ).scalar_one_or_none()
    if plan_row is not None:
        concepts = [c for c in (plan_row.concepts or []) if isinstance(c, dict)]
        ctx["concepts"] = [
            {"id": c.get("id"), "title": c.get("title"), "status": c.get("status")}
            for c in concepts[:20]
        ]
        ctx["covered_concepts"] = [c.get("id") for c in concepts if c.get("status") == "completed"]
        ctx["pending_concepts"] = [c.get("id") for c in concepts if c.get("status") != "completed"]
    ckpt = (
        await db.execute(select(LessonCheckpoint).where(LessonCheckpoint.lesson_id == lesson_id))
    ).scalar_one_or_none()
    if ckpt is not None and isinstance(ckpt.state, dict):
        st = ckpt.state
        for key in ("current_concept", "progress", "completed_concepts", "pending_concepts"):
            if st.get(key) is not None:
                ctx[key] = st.get(key)
        ts = st.get("teaching_state") if isinstance(st.get("teaching_state"), dict) else {}
        if ts.get("recommended_action"):
            ctx["recommended_action"] = ts.get("recommended_action")
    return ctx


def _extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object found in model response")
    payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("model response JSON is not an object")
    return payload


_SVG_SOURCE_KEYS = ("svg", "svg_tags", "svg_document", "diagram", "content")


def _svg_source_from_model(raw: Any) -> str:
    """Pull the SVG document out of a text-model response.

    Accepts a raw ``<svg>...</svg>`` document, a markdown-fenced document, or
    (for robustness) a JSON wrapper such as ``{"svg": "..."}``. The actual
    validity check happens in :func:`sanitize_svg`.
    """
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except ValueError:
                return text
            if isinstance(obj, Mapping):
                return _svg_source_from_model(obj)
            return text
        return text
    if isinstance(raw, Mapping):
        for key in _SVG_SOURCE_KEYS:
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    return str(raw)


async def call_board_director(context: IntentContext) -> dict[str, Any]:
    """Call Qwen3.7-Flash (OpenAI-compatible) and return the raw plan dict.

    Raises :class:`IntentHandlingError` for timeouts, rate limits, bad response
    shapes and unparseable JSON — the caller decides whether to retry once.
    """
    settings = get_settings()
    api_key = settings.effective_board_director_api_key
    if not api_key:
        raise IntentHandlingError(
            "Board director model is not configured", code="qwen_unavailable", retryable=False
        )
    region_rect = layout.REGION_RECTS.get(str(context.region_hint or "full"), layout.REGION_RECTS["full"])
    user_payload = {
        "lesson_context": {
            "topic": context.lesson_state.get("topic"),
            "subject": context.lesson_state.get("subject"),
            "current_concept": context.lesson_state.get("current_concept")
            or context.lesson_state.get("current_concept_title"),
            "concept_list": context.lesson_state.get("concepts"),
        },
        "recent_transcript": context.transcript,
        "current_board_content": context.board_summary,
        "visual_intent": context.intent,
        "focus": context.focus,
        "available_region": {
            "name": context.region_hint or "full",
            "x": region_rect[0],
            "y": region_rect[1],
            "w": region_rect[2],
            "h": region_rect[3],
        },
        "canvas": {"width": 1.0, "height": 1.0, "origin": "top_left", "y_down": True},
        "drawing_protocol": {
            "name": "clasrum.drawing",
            "version": 1,
            "limits": {
                "max_elements": MAX_ELEMENTS,
                "max_stages": MAX_STAGES,
                "max_path_segments": MAX_PATH_SEGMENTS,
                "max_points_per_polyline": MAX_POINTS,
                "max_text_length": MAX_TEXT_LENGTH,
            },
            "response_schema_hint": _PLAN_SCHEMA_HINT,
        },
    }
    body = {
        "model": settings.board_director_model,
        "temperature": 0.4,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
        # Qwen3 flash is much faster in non-thinking mode for structured drawing plans.
        "enable_thinking": False,
    }
    timeout = min(float(settings.board_director_timeout_seconds), MODEL_TIMEOUT_SECONDS)
    url = settings.board_director_base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    max_attempts = 3
    last_exc: IntentHandlingError | None = None

    for attempt in range(1, max_attempts + 1):
        t0 = time.perf_counter()
        logger.info(
            "board_director request_started model=%s timeout_s=%.1f intent_chars=%s attempt=%s/%s",
            settings.board_director_model,
            timeout,
            len(context.intent),
            attempt,
            max_attempts,
        )
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, headers=headers, json=body)
            duration_ms = (time.perf_counter() - t0) * 1000
            logger.info(
                "board_director response_received duration_ms=%.1f status=%s model=%s attempt=%s",
                duration_ms,
                response.status_code,
                settings.board_director_model,
                attempt,
            )
            if response.status_code == 429:
                raise IntentHandlingError(
                    "Board director is rate limited", code="qwen_rate_limited", retryable=True
                )
            if response.status_code >= 500:
                raise IntentHandlingError(
                    f"Board director returned HTTP {response.status_code}",
                    code="qwen_unavailable",
                    retryable=True,
                )
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except IntentHandlingError as exc:
            last_exc = exc
            if exc.retryable and attempt < max_attempts:
                backoff = 0.4 * attempt
                logger.warning(
                    "board_director retrying attempt=%s/%s code=%s backoff_s=%.1f",
                    attempt,
                    max_attempts,
                    exc.code,
                    backoff,
                )
                await asyncio.sleep(backoff)
                continue
            raise
        except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
            last_exc = IntentHandlingError("Board director timed out", code="qwen_unavailable", retryable=True)
            logger.warning("board_director timeout attempt=%s: %s", attempt, exc)
            if attempt < max_attempts:
                await asyncio.sleep(0.4 * attempt)
                continue
            raise last_exc from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            retryable = status >= 500 or status == 429
            last_exc = IntentHandlingError(
                f"Board director returned HTTP {status}",
                code="qwen_unavailable",
                retryable=retryable,
            )
            logger.warning("board_director http_error status=%s attempt=%s", status, attempt)
            if retryable and attempt < max_attempts:
                await asyncio.sleep(0.4 * attempt)
                continue
            raise last_exc from exc
        except httpx.HTTPError as exc:
            last_exc = IntentHandlingError("Board director request failed", code="qwen_unavailable", retryable=True)
            logger.warning("board_director request_failed attempt=%s: %s", attempt, exc)
            if attempt < max_attempts:
                await asyncio.sleep(0.4 * attempt)
                continue
            raise last_exc from exc
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("board_director bad_response_shape attempt=%s: %s", attempt, exc)
            raise IntentHandlingError("Board director response shape was invalid", retryable=True) from exc

        try:
            plan = _extract_json(content if isinstance(content, str) else json.dumps(content))
        except Exception as exc:
            logger.warning("board_director json_parse_failed attempt=%s: %s", attempt, exc)
            raise IntentHandlingError("Board director returned invalid JSON", retryable=True) from exc
        return plan

    if last_exc is not None:
        raise last_exc
    raise IntentHandlingError("Board director failed", code="qwen_unavailable", retryable=True)



_SVG_SYSTEM_PROMPT = (
    "You are the Illustration Artist for a live tutoring blackboard. "
    "You create ONE compact, scientifically accurate SVG illustration for the "
    "exact teaching brief: a clean educational diagram with real structures, "
    "proportions and relationships, not a generic box-and-arrow chain. Favour "
    "simple primitives over long hand-drawn paths so the response arrives "
    "fast; accuracy and readable labels matter more than decoration.\n"
    "Output ONLY ONE complete SVG document and NOTHING else: no markdown "
    "fences, no commentary, no JSON wrapper, no extra keys. The response must "
    "begin with <svg and end with </svg>. Do not write board text, keywords "
    "or explanations: the realtime teacher writes key terms itself while "
    "speaking.\n"
    "SVG rules: the document must begin with <svg and end with </svg>; use "
    "xmlns=\"http://www.w3.org/2000/svg\" and viewBox=\"0 0 480 300\"; all "
    "attributes use double quotes; escape bare ampersands as &amp;. Allowed "
    "elements only: g, rect, circle, ellipse, line, polyline, polygon, path, "
    "text, tspan, defs, marker, linearGradient, radialGradient, stop, title, desc. "
    "Never use script, foreignObject, image, external URLs, event handlers or "
    "CSS url() references. Transparent background.\n"
    "Visual quality: use vibrant, high-contrast strokes and translucent but "
    "visible fills (cyan #00D9FF, blue #2979FF, violet #B388FF, coral #FF5252, "
    "yellow #FFD740, lime #76FF03, orange #FF9100, pink #FF80AB, teal #1DE9B6); "
    "no black, grey or off-white ink because the board is black. Draw arrows "
    "with marker heads for direction, causality and flow. Include accurate "
    "short equations as plain text where they govern the concept.\n"
    "LABELS ARE CRITICAL: every label must be a real term from the lesson, "
    "1..6 words, with font-size >= 18px. Place each label in a clear empty "
    "margin or badge beside the feature it names, never on top of another "
    "label or dense strokes. Use leader lines from label to feature when the "
    "feature is crowded. Reserve generous spacing: do not overlap labels, "
    "shapes or equations. Use at most 12 primitive elements and no gradients "
    "(arrowhead markers are fine). Keep the whole SVG under 1100 characters "
    "so it reaches the student within seconds.\n"
    "If you are given validation_feedback, it means your previous SVG was "
    "rejected. Correct exactly those errors and return a new, complete, valid "
    "SVG document; do not explain the correction. Return only the SVG tags."
)


async def call_svg_director(
    context: IntentContext, brief: str, *, feedback: str = ""
) -> str:
    """Direct request to the text model for one SVG document."""
    settings = get_settings()
    api_key = settings.effective_board_director_api_key
    if not api_key:
        raise IntentHandlingError(
            "Illustration model is not configured", code="qwen_unavailable", retryable=False
        )
    region_rect = layout.REGION_RECTS.get(str(context.region_hint or "full"), layout.REGION_RECTS["full"])
    user_payload = {
        "lesson_context": {
            "topic": context.lesson_state.get("topic"),
            "subject": context.lesson_state.get("subject"),
            "current_concept": context.lesson_state.get("current_concept")
            or context.lesson_state.get("current_concept_title"),
        },
        "visual_brief": brief,
        "available_region": {
            "x": region_rect[0], "y": region_rect[1],
            "w": region_rect[2], "h": region_rect[3],
        },
        "canvas": {"viewBox": "0 0 480 300"},
    }
    if feedback:
        user_payload["validation_feedback"] = feedback[:800]
        user_payload["instruction"] = (
            "Your previous SVG was rejected. Fix these issues and return ONE complete valid SVG only: "
            + feedback[:400]
        )
    body = {
        "model": settings.board_director_model,
        "temperature": 0.15,
        # A compact, bounded SVG keeps the perceived wait short; the model is
        # told to stay small by the system prompt and cannot exceed this cap.
        "max_tokens": SVG_MAX_TOKENS,
        # qwen3.7-flash reasons by default on this endpoint, adding seconds of
        # latency before the first SVG byte. Drawing is a template-filling task.
        "enable_thinking": False,
        # Stream deltas so time-to-first-byte is logged and the response is
        # assembled without waiting for the whole HTTP body.
        "stream": True,
        "messages": [
            {"role": "system", "content": _SVG_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }
    timeout = min(float(settings.board_director_timeout_seconds), SVG_MODEL_TIMEOUT_SECONDS)
    url = settings.board_director_base_url.rstrip("/") + "/chat/completions"
    t0 = time.perf_counter()
    logger.info(
        "illustration.model.request.start model=%s timeout_s=%.1f brief_chars=%d feedback=%s",
        settings.board_director_model, timeout, len(brief or ""), bool(feedback),
    )
    content = ""
    first_byte_ms = 0.0
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST",
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=body,
            ) as response:
                if response.status_code == 429:
                    raise IntentHandlingError("Illustration model is rate limited", code="qwen_rate_limited", retryable=True)
                if response.status_code >= 500:
                    raise IntentHandlingError(
                        f"Illustration model returned HTTP {response.status_code}",
                        code="qwen_unavailable", retryable=True,
                    )
                response.raise_for_status()
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except (ValueError, TypeError):
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    piece = (choices[0].get("delta") or {}).get("content") or ""
                    if not piece:
                        continue
                    if not first_byte_ms:
                        first_byte_ms = (time.perf_counter() - t0) * 1000
                    content += piece
        dt_ms = (time.perf_counter() - t0) * 1000
        logger.info(
            "illustration.model.http.done status=%s ms=%.1f ttfb_ms=%.1f",
            response.status_code, dt_ms, first_byte_ms,
        )
        if not content.strip():
            raise IntentHandlingError(
                "Illustration model returned an empty response",
                code="qwen_unavailable", retryable=True,
            )
    except IntentHandlingError:
        raise
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("illustration.model.request.failed ms=%.1f error=%s", (time.perf_counter() - t0) * 1000, exc)
        raise IntentHandlingError(
            f"Illustration model request failed: {exc}", code="qwen_unavailable", retryable=True
        ) from exc
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    logger.info("illustration.model.response.done ms=%.1f chars=%d", (time.perf_counter() - t0) * 1000, len(content))
    return content



# ---------------------------------------------------------------------------
# Incremental drawing batches
# ---------------------------------------------------------------------------

async def call_board_director_batch(
    context: IntentContext,
    *,
    batch_index: int,
    batch_size: int,
    already_emitted_ids: list[str],
    already_emitted_stages: list[dict[str, Any]],
    reserved_region: dict[str, float],
    feedback: str = "",
) -> dict[str, Any]:
    """Call the drawing model for ONE incremental batch of structured output.

    The model is asked for up to ``batch_size`` NEW elements (never repeating
    already-emitted ids) plus a ``done`` flag. Returns the raw response dict.
    Raises :class:`IntentHandlingError` for transport/shape failures.
    """
    emitted_summary = json.dumps(already_emitted_ids, ensure_ascii=False)
    stages_summary = json.dumps(already_emitted_stages, ensure_ascii=False)
    batch_instruction = (
        f"\n\n[INCREMENTAL BATCH {batch_index}] Produce ONLY ONE batch of at most "
        f"{batch_size} NEW drawing elements (never repeat already-emitted element "
        f"ids: {emitted_summary}). Preserve stable ids, drawing order and stage "
        f"relationships; stages already declared: {stages_summary}. Draw inside "
        f"the reserved region {json.dumps(reserved_region)}. "
        "Respond with STRICT JSON only: {\"protocol\":\"clasrum.drawing\","
        "\"version\":1,\"title\":...,\"elements\":[...new elements only...],"
        "\"stages\":[...optional additions referencing emitted ids only...],"
        "\"triggers\":[...optional...],\"done\":<true when the illustration is "
        "fully generated after this batch, otherwise false>}. "
        "Every element in this batch must be independently valid. "
        "Do NOT return elements outside this batch; do NOT return a complete plan."
    )
    if feedback:
        batch_instruction += (
            f" Your previous batch was rejected by the validator: {feedback} "
            "Produce a corrected batch."
        )
    batch_context = IntentContext(
        board_summary=context.board_summary,
        lesson_state=context.lesson_state,
        transcript=context.transcript,
        intent=context.intent + batch_instruction,
        focus=context.focus,
        region_hint=context.region_hint,
    )
    raw = await call_board_director(batch_context)
    if not isinstance(raw, Mapping):
        raise IntentHandlingError("Board director response shape was invalid", retryable=True)
    return dict(raw)


def _validate_drawing_batch(
    raw: Mapping[str, Any],
    *,
    already_emitted_ids: list[str],
    batch_size: int,
) -> dict[str, Any]:
    """Independently validate one incremental batch (protocol v1 elements).

    Returns ``{"elements", "stages", "triggers", "done", "title", ...}``.
    Raises :class:`IntentHandlingError` if the batch itself is invalid.
    """
    raw_elements = raw.get("elements") if isinstance(raw.get("elements"), list) else []
    emitted = set(str(i) for i in already_emitted_ids)
    repaired: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, element in enumerate(raw_elements):
        cleaned = _repair_element(element, len(already_emitted_ids) + index)
        if cleaned is None:
            continue
        element_id = str(cleaned.get("id") or "")
        # Stable ids preserved; never duplicate an element within/across batches.
        if not element_id or element_id in emitted or element_id in seen:
            continue
        seen.add(element_id)
        repaired.append(cleaned)

    # Validate the batch as a standalone protocol plan (stage references are
    # synthesized for this batch only; cross-batch references are merged later).
    synthetic_stages = _synthesize_batch_stages(repaired)
    title = raw.get("title") if isinstance(raw.get("title"), str) else "Lesson illustration"
    batch_plan = {
        "protocol": "clasrum.drawing",
        "version": 1,
        "title": title[:200] or "Lesson illustration",
        "elements": repaired,
        "stages": synthetic_stages,
    }
    try:
        parsed = parse_drawing_plan(batch_plan)
    except DrawingPlanError as exc:
        raise IntentHandlingError(
            f"invalid drawing batch: {exc}", code="invalid_arguments", retryable=True
        ) from None
    elements = [element.to_payload() for element in parsed.elements]

    # Honour explicit completion; infer a complete single response otherwise.
    if "done" in raw:
        done = bool(raw.get("done"))
    elif "complete" in raw:
        done = bool(raw.get("complete"))
    elif raw.get("partial") is True or raw.get("has_more") is True:
        done = False
    else:
        done = True

    stages_in = raw.get("stages") if isinstance(raw.get("stages"), list) else []
    triggers_in = raw.get("triggers") if isinstance(raw.get("triggers"), list) else []

    out_triggers: list[dict[str, Any]] = [dict(t) for t in triggers_in if isinstance(t, dict)]
    # Every stage after stage 1 gets a keyword reveal cue (existing contract);
    # never duplicate a model-supplied trigger. Prefer model-provided stage
    # descriptions for cue words.
    out_stages: list[dict[str, Any]] = [dict(s) for s in stages_in if isinstance(s, dict)]
    model_stage_by_num = {}
    for stage in stages_in:
        if isinstance(stage, dict):
            try:
                model_stage_by_num[int(stage.get("stage"))] = stage
            except (TypeError, ValueError):
                continue
    existing_reveal = {
        str(t.get("stage"))
        for t in out_triggers
        if str(t.get("action") or "").lower() == "reveal"
    } | {
        str(t.get("target"))
        for t in out_triggers
        if str(t.get("action") or "").lower() == "reveal"
    }
    for stage in sorted(synthetic_stages, key=lambda s: int(s.get("stage", 0))):
        stage_num = int(stage.get("stage", 0))
        if stage_num <= 1:
            continue
        target = f"stage_{stage_num}"
        if str(stage_num) in existing_reveal or target in existing_reveal:
            continue
        model_stage = model_stage_by_num.get(stage_num, {})
        description = str(model_stage.get("description") or stage.get("description") or "")
        match = re.search(r"Cue:\s*(.+?)(?:\s+[\u2014-]\s+|$)", description, flags=re.I)
        cue_source = match.group(1) if match else description
        cue_words = re.findall(r"[\w'-]+", cue_source)[:6]
        out_triggers.append({
            "phrase": " ".join(cue_words) or f"stage {stage_num}",
            "target": target,
            "action": "reveal",
            "cooldown_ms": 60000,
            "max_fires": 1,
        })

    return {
        # Never truncate model output: preserve all validated elements +
        # ordering; batch sizing is guidance to the model, not a filter.
        "elements": elements,
        "stages": out_stages,
        "triggers": out_triggers,
        "done": done,
        "title": title,
        "focus": raw.get("focus") if isinstance(raw.get("focus"), dict) else None,
    }


def _synthesize_batch_stages(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Minimal per-batch stage skeleton so a partial batch validates standalone."""
    by_stage: dict[int, list[str]] = {}
    for element in elements:
        try:
            stage_num = int(element.get("stage", 1))
        except (TypeError, ValueError):
            stage_num = 1
        stage_num = max(1, min(12, stage_num))
        element["stage"] = stage_num
        by_stage.setdefault(stage_num, []).append(str(element.get("id")))
    return [
        {"stage": stage_num, "description": f"stage {stage_num}", "element_ids": ids}
        for stage_num, ids in sorted(by_stage.items())
    ]


def _filter_triggers(triggers: list[dict[str, Any]], emitted_ids: set[str]) -> list[dict[str, Any]]:
    """Keep triggers whose target resolves to an emitted element or stage."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for trigger in triggers:
        if not isinstance(trigger, dict):
            continue
        target = str(trigger.get("target") or "")
        if target and not (target in emitted_ids or target.startswith("stage_")):
            continue
        key = (str(trigger.get("phrase", "")), target, str(trigger.get("action", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(trigger))
    return out


_CLOSED_KINDS = {"polygon", "rectangle", "ellipse"}


def _repair_color(value: Any, default: str = "cyan") -> str:
    """Repair a generated illustration colour into the bright palette."""
    return sanitize_illustration_color(value, default=default)


def _clamp(value: Any, low: float, high: float, default: float | None = None) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return min(high, max(low, number))


def _repair_path_segments(raw_segments: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_segments, list):
        return []
    repaired: list[dict[str, Any]] = []
    for raw in raw_segments:
        if not isinstance(raw, dict):
            continue
        seg = dict(raw)
        op = str(seg.get("op") or "").lower()
        if op not in {"move", "line", "quad", "cubic", "arc", "close"}:
            continue
        if op in {"move", "line"}:
            if not isinstance(seg.get("point"), dict):
                continue
        elif op == "quad":
            if not isinstance(seg.get("control"), dict) or not isinstance(seg.get("point"), dict):
                if isinstance(seg.get("point"), dict):
                    seg["op"] = "line"
                else:
                    continue
        elif op == "cubic":
            if (
                not isinstance(seg.get("c1"), dict)
                or not isinstance(seg.get("c2"), dict)
                or not isinstance(seg.get("point"), dict)
            ):
                if isinstance(seg.get("point"), dict):
                    seg["op"] = "line"
                else:
                    continue
        elif op == "arc":
            required = ("center", "rx", "ry", "start_angle", "sweep_angle")
            if any(seg.get(key) is None for key in required):
                continue
        repaired.append(seg)
    if repaired and str(repaired[0].get("op")) == "close":
        return []
    return repaired


def _repair_element(raw: Any, index: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    element = dict(raw)
    kind = str(element.get("kind") or "").strip().lower()
    if kind in {"circle", "oval"}:
        kind = "ellipse"
    if kind not in {
        "line", "polyline", "polygon", "rectangle", "ellipse", "arc",
        "quad_bezier", "cubic_bezier", "path", "text", "arrow",
    }:
        # Leave unsupported kinds untouched so strict validation can reject them
        # and trigger the normal bounded correction retry.
        return element
    geometry = element.get("geometry")
    if not isinstance(geometry, dict):
        return element
    geometry = dict(geometry)
    if kind == "ellipse":
        radius = geometry.get("radius", geometry.get("r"))
        if radius is not None:
            geometry.setdefault("rx", radius)
            geometry.setdefault("ry", radius)
        if "center" not in geometry and isinstance(geometry.get("position"), dict):
            geometry["center"] = geometry["position"]
    if kind == "path":
        segments = _repair_path_segments(geometry.get("segments"))
        if not segments:
            return None
        geometry["segments"] = segments
    if kind == "text":
        text = geometry.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        geometry["text"] = text[:500]
        if "font_scale" in geometry:
            font_scale = _clamp(geometry.get("font_scale"), 0.5, 2.5)
            if font_scale is None:
                geometry.pop("font_scale", None)
            else:
                geometry["font_scale"] = font_scale
        if "align" in geometry and geometry.get("align") not in {"left", "center", "right"}:
            geometry.pop("align", None)

    segment_list = geometry.get("segments") if kind == "path" else None
    closed = (
        kind in _CLOSED_KINDS
        or (kind == "polyline" and bool(geometry.get("closed")))
        or (
            kind == "path"
            and isinstance(segment_list, list)
            and any(str(seg.get("op")) == "close" for seg in segment_list if isinstance(seg, dict))
        )
    )
    style = element.get("style")
    style = dict(style) if isinstance(style, dict) else {}
    if "stroke_width" in style:
        width = _clamp(style.get("stroke_width"), 0.2, 4.0)
        style["stroke_width"] = width if width is not None else 1.0
    if "stroke_color" in style:
        style["stroke_color"] = _repair_color(style.get("stroke_color"))
    if "fill_color" in style:
        style["fill_color"] = _repair_color(style.get("fill_color"))
    for key in ("stroke_opacity", "fill_opacity"):
        if key in style:
            opacity = _clamp(style.get(key), 0.0, 1.0)
            if opacity is None:
                style.pop(key, None)
            else:
                style[key] = opacity
    if "dash" in style:
        raw_dash = style.get("dash")
        if isinstance(raw_dash, list):
            dash = [
                value
                for value in (
                    _clamp(item, 0.05, 50.0) for item in raw_dash[:16]
                )
                if value is not None
            ]
            if dash:
                style["dash"] = dash
            else:
                style.pop("dash", None)
        else:
            style.pop("dash", None)
    for key, allowed in (
        ("line_cap", {"butt", "round", "square"}),
        ("line_join", {"miter", "round", "bevel"}),
    ):
        if key in style and style.get(key) not in allowed:
            style.pop(key, None)
    if not closed:
        style.pop("fill_color", None)
        style.pop("fill_opacity", None)

    raw_id = str(element.get("id") or f"element_{index + 1}").strip()
    clean_id = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in raw_id)[:64]
    if not clean_id or not clean_id[0].isalnum():
        clean_id = f"element_{index + 1}"

    stage = int(_clamp(element.get("stage"), 1, 12, 1) or 1)
    layer = int(_clamp(element.get("layer"), 0, 5, 1) or 0)
    duration = int(_clamp(element.get("duration_ms"), 600, 6000, 1400) or 1400)
    delay = int(_clamp(element.get("delay_ms"), 0, 3000, 0) or 0)

    # Optional subtle motion. It never controls visibility: the element is
    # already complete on screen, animation only adds a quiet accent.
    animation: dict[str, Any] | None = None
    raw_animation = element.get("animation")
    if isinstance(raw_animation, dict):
        motion = str(raw_animation.get("kind") or "").strip().lower()
        if motion in {"flow", "translate", "rotate", "pulse"}:
            amplitude = _clamp(raw_animation.get("amplitude"), 0.05, 0.35, 0.15)
            period = int(_clamp(raw_animation.get("period_ms"), 1200, 8000, 2400) or 2400)
            phase = int(_clamp(raw_animation.get("phase_ms"), 0, 8000, 0) or 0)
            animation = {
                "kind": motion,
                "amplitude": amplitude if amplitude is not None else 0.15,
                "period_ms": period,
                "phase_ms": phase,
            }

    repaired_element: dict[str, Any] = {
        "id": clean_id,
        "kind": kind,
        "geometry": geometry,
        "style": style,
        "layer": layer,
        "stage": stage,
        "duration_ms": duration,
        "delay_ms": delay,
    }
    if animation is not None:
        repaired_element["animation"] = animation
    return repaired_element


def _repair_drawing_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Repair common model deviations before strict protocol validation."""
    source = dict(plan)
    raw_elements = source.get("elements") if isinstance(source.get("elements"), list) else []
    elements: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    used_labels: set[tuple[str, str, str]] = set()
    for index, raw in enumerate(raw_elements):
        element = _repair_element(raw, index)
        if element is None:
            continue
        if element["kind"] == "text":
            geometry = element.get("geometry") if isinstance(element.get("geometry"), Mapping) else {}
            position = geometry.get("position") if isinstance(geometry.get("position"), Mapping) else {}
            pos_key = ":".join(
                f"{round(float(position.get(axis) or 0.0), 3)}" for axis in ("x", "y")
            )
            label_key = (_semantic_key(geometry.get("text")), pos_key)
            if label_key in used_labels:
                continue
            used_labels.add(label_key)
        element_id = element["id"]
        if element_id in used_ids:
            suffix = 2
            while f"{element_id}_{suffix}" in used_ids:
                suffix += 1
            element_id = f"{element_id}_{suffix}"[:64]
            element["id"] = element_id
        used_ids.add(element_id)
        elements.append(element)

    if not elements:
        return source

    raw_stages = source.get("stages") if isinstance(source.get("stages"), list) else []
    original_stages: dict[int, dict[str, Any]] = {}
    for raw_stage in raw_stages:
        if not isinstance(raw_stage, dict):
            continue
        stage_num = int(_clamp(raw_stage.get("stage"), 1, 12, 1) or 1)
        original_stages[stage_num] = raw_stage

    by_stage: dict[int, list[str]] = {}
    for element in elements:
        stage_num = int(_clamp(element.get("stage"), 1, 12, 1) or 1)
        element["stage"] = stage_num
        stage_ids = by_stage.setdefault(stage_num, [])
        element_id = str(element.get("id", ""))
        if element_id not in stage_ids:
            stage_ids.append(element_id)

    stages: list[dict[str, Any]] = []
    for stage_num in sorted(by_stage):
        original = original_stages.get(stage_num, {})
        description = str(original.get("description") or "").strip()[:240] or f"Stage {stage_num}"
        pause = int(_clamp(original.get("pause_ms"), 900, 3000, 1400) or 1400)
        stages.append(
            {
                "stage": stage_num,
                "description": description,
                "element_ids": by_stage[stage_num],
                "pause_ms": pause,
            }
        )

    title = source.get("title")
    if not isinstance(title, str) or not title.strip():
        title = "Lesson illustration"
    repaired: dict[str, Any] = {
        "protocol": "clasrum.drawing",
        "version": 1,
        "title": title[:200],
        "elements": elements,
        "stages": stages,
    }

    focus = source.get("focus")
    if isinstance(focus, dict):
        target_ids = focus.get("target_ids")
        if isinstance(target_ids, list):
            clean_targets: list[str] = []
            for target in target_ids:
                target_id = str(target)
                if target_id in used_ids and target_id not in clean_targets:
                    clean_targets.append(target_id)
        else:
            clean_targets = []
        repaired["focus"] = {**focus, "target_ids": clean_targets}
    # Every stage after the outline gets a keyword cue. The tutor says the cue
    # while explaining that part, and the client reveals only that stage.
    def _cue_from_description(description: str, stage_num: int) -> str:
        match = re.search(r"Cue:\s*(.+?)(?:\s+[—-]\s+|$)", description, flags=re.I)
        cue = match.group(1) if match else description
        words = re.findall(r"[\w'-]+", cue)[:6]
        return " ".join(words) or f"stage {stage_num}"

    raw_triggers = source.get("triggers")
    triggers: list[dict[str, Any]] = []
    if isinstance(raw_triggers, list):
        for trigger in raw_triggers:
            if not isinstance(trigger, dict):
                continue
            target = str(trigger.get("target") or "")
            if target in used_ids or re.fullmatch(r"stage_\d+", target):
                triggers.append(dict(trigger))

    existing_reveal_stages = {
        int(str(trigger.get("stage")))
        for trigger in triggers
        if str(trigger.get("action") or "").lower() == "reveal"
        and str(trigger.get("stage") or "").isdigit()
    }
    for stage in stages:
        stage_num = int(stage["stage"])
        if stage_num <= 1:
            continue
        target = f"stage_{stage_num}"
        if stage_num in existing_reveal_stages or any(
            str(trigger.get("target")) == target for trigger in triggers
        ):
            continue
        triggers.append(
            {
                "phrase": _cue_from_description(
                    str(stage.get("description") or ""), stage_num
                ),
                "target": target,
                "action": "reveal",
                "cooldown_ms": 60000,
                "max_fires": 1,
            }
        )
    if triggers:
        repaired["triggers"] = triggers
    return repaired


def validate_drawing_plan(plan: Mapping[str, Any], *, repair: bool = False) -> dict[str, Any]:
    """Validate + normalize a generative drawing plan (protocol v1).

    Args:
        plan: the raw plan dict from the model.
        repair: if True, apply model deviation repairs before strict validation.

    Returns the cleaned plan payload ready for the ``draw_plan`` event.
    Raises :class:`IntentHandlingError` with a model-actionable message.
    """
    if repair:
        plan = _repair_drawing_plan(plan)
    try:
        parsed = parse_drawing_plan(plan)
    except DrawingPlanError as exc:
        raise IntentHandlingError(
            f"invalid drawing plan: {exc}", code="invalid_arguments", retryable=True
        ) from None
    return parsed.to_payload()


def fit_plan_to_region(
    payload: dict[str, Any], region: tuple[float, float, float, float]
) -> dict[str, Any]:
    """Uniformly scale + translate a validated plan payload into ``region``.

    Preserves the illustration's aspect ratio and internal proportions. Plans
    that already fit inside the region pass through unchanged.
    """
    boxes = plan_element_bounds(payload)
    if not boxes:
        return payload
    min_x = min(box[0] for box in boxes)
    min_y = min(box[1] for box in boxes)
    max_x = max(box[0] + box[2] for box in boxes)
    max_y = max(box[1] + box[3] for box in boxes)
    rx, ry, rw, rh = region
    if min_x >= rx - 1e-6 and min_y >= ry - 1e-6 and max_x <= rx + rw + 1e-6 and max_y <= ry + rh + 1e-6:
        return payload  # already inside the requested region
    width = max(max_x - min_x, 1e-6)
    height = max(max_y - min_y, 1e-6)
    scale = min(rw / width, rh / height) * 0.94
    scale = max(0.02, min(scale, 4.0))
    center_x = rx + rw / 2 - scale * (min_x + max_x) / 2
    center_y = ry + rh / 2 - scale * (min_y + max_y) / 2

    def point(p: Any) -> dict[str, float]:
        if not isinstance(p, dict):
            return {"x": 0.0, "y": 0.0}
        x = p.get("x")
        y = p.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return {"x": 0.0, "y": 0.0}
        return {"x": round(x * scale + center_x, 4), "y": round(y * scale + center_y, 4)}

    def clamp01(value: float) -> float:
        return round(min(1.0, max(0.0, value)), 4)

    for element in payload.get("elements", []):
        if not isinstance(element, dict):
            continue
        kind = element.get("kind")
        geometry = element.get("geometry")
        if not isinstance(geometry, dict):
            continue
        element["geometry"] = geometry = dict(geometry)
        if kind in {"line", "arrow"}:
            geometry["start"] = point(geometry.get("start"))
            geometry["end"] = point(geometry.get("end"))
        elif kind in {"polyline", "polygon"}:
            geometry["points"] = [point(p) for p in (geometry.get("points") or [])]
        elif kind == "rectangle":
            position = geometry.get("position") or {}
            size = geometry.get("size") or {}
            new_pos = point(position)
            new_w = _num(size.get("w"), 0.0) * scale
            new_h = _num(size.get("h"), 0.0) * scale
            geometry["position"] = new_pos
            geometry["size"] = {
                "w": clamp01(new_w) or 0.001,
                "h": clamp01(new_h) or 0.001,
            }
        elif kind in {"ellipse", "arc"}:
            geometry["center"] = point(geometry.get("center"))
            rx_value = _num(geometry.get("rx"), 0.0) * scale
            ry_value = _num(geometry.get("ry"), 0.0) * scale
            geometry["rx"] = clamp01(rx_value) or 0.001
            geometry["ry"] = clamp01(ry_value) or 0.001
            if kind == "ellipse":
                geometry["rx"] = max(geometry["rx"], 0.001)
                geometry["ry"] = max(geometry["ry"], 0.001)
        elif kind in {"quad_bezier", "cubic_bezier"}:
            geometry["start"] = point(geometry.get("start"))
            geometry["end"] = point(geometry.get("end"))
            for key in ("control", "c1", "c2"):
                if geometry.get(key) is not None:
                    geometry[key] = point(geometry[key])
        elif kind == "path":
            segments = []
            for segment in geometry.get("segments") or []:
                if not isinstance(segment, dict):
                    continue
                new_segment = dict(segment)
                for key in ("point", "control", "c1", "c2", "center"):
                    if new_segment.get(key) is not None:
                        new_segment[key] = point(new_segment[key])
                for key in ("rx", "ry"):
                    if new_segment.get(key) is not None:
                        new_segment[key] = clamp01(_num(new_segment[key], 0.0) * scale) or 0.001
                segments.append(new_segment)
            geometry["segments"] = segments
        elif kind == "text":
            geometry["position"] = point(geometry.get("position"))
            font_scale = _num(geometry.get("font_scale"), 1.0) * scale
            # Protocol v1 and the Flutter parser both require [0.5, 2.5].
            geometry["font_scale"] = round(max(0.5, min(2.5, font_scale)), 4)
    return payload


def _num(value: Any, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


class BoardIntentHandler:
    """Orchestrates intent -> generative plan -> board event."""

    def __init__(
        self,
        board: BoardService | None = None,
        registry: ToolRegistry | None = None,
        trigger_system: TranscriptTriggerSystem | None = None,
    ) -> None:
        self._board = board or BoardService()
        self._registry = registry or ToolRegistry(board=self._board)
        self._trigger_system = trigger_system

    async def handle(
        self,
        db: AsyncSession,
        lesson_id: str,
        arguments: Mapping[str, Any],
        *,
        source: str = "qwen_tool",
        animate: bool = True,
    ) -> dict[str, Any]:
        intent = _clean_text(arguments.get("intent"), 1000)
        if not intent:
            return {"ok": False, "error": "invalid_arguments", "message": "intent is required", "retryable": True}
        focus = str(arguments.get("focus") or "new_content")
        if focus not in FOCUS_VALUES:
            focus = "new_content"
        region_hint = arguments.get("region_hint")
        if region_hint is not None and str(region_hint) not in REGION_HINTS:
            region_hint = None

        logger.info("board_intent received lesson=%s focus=%s intent=%s", lesson_id, focus, intent[:160])
        try:
            document = await self._board.reconstruct_document(db, lesson_id)
        except Exception:
            # Missing/empty board state is valid (new lesson) – start from empty.
            document = {"elements": [], "last_sequence": 0}
        board_summary = summarize_board(document)
        duplicate = duplicate_plan_result(document, intent)
        if duplicate is not None:
            return duplicate
        lesson_state = await fetch_lesson_context(db, lesson_id)
        transcript = await fetch_recent_transcript(db, lesson_id)

        t_model = time.perf_counter()

        # Re-read state under the lesson lock: another tool could have written
        # to the board. Reserve the drawing region BEFORE generating anything
        # so the board can show the waiting pen immediately and the drawing
        # director is told exactly which region to draw inside.
        async with layout.board_layout_lock(lesson_id):
            try:
                document = await self._board.reconstruct_document(db, lesson_id)
            except Exception:
                document = {"elements": [], "last_sequence": 0}
            duplicate = duplicate_plan_result(document, intent)
            if duplicate is not None:
                return duplicate
            manager = layout.BlackboardLayoutManager(document)
            preferred_region = str(region_hint) if region_hint else None
            try:
                _, region_rect = manager.find_region_for_visual(
                    width=RESERVED_DRAWING_WIDTH,
                    height=RESERVED_DRAWING_HEIGHT,
                    preferred=preferred_region,
                )
            except layout.LayoutNoSpaceError as exc:
                # Automatic fresh page, same protocol as write_on_board:
                # only burn a page transition if the reserved visual region
                # fits an empty page. Previous pages stay in history.
                active_page = int(document.get("active_page") or 0)
                try:
                    layout.BlackboardLayoutManager(
                        {"elements": [], "active_page": active_page + 1}
                    ).find_region_for_visual(
                        width=RESERVED_DRAWING_WIDTH,
                        height=RESERVED_DRAWING_HEIGHT,
                        preferred=preferred_region,
                    )
                except layout.LayoutNoSpaceError:
                    raise IntentHandlingError(str(exc), code=exc.code, retryable=True) from None
                from app.board.service import EVENT_CLEAR
                from app.db.constants import BoardEventSource

                await self._board.append_event(
                    db,
                    lesson_id,
                    EVENT_CLEAR,
                    {
                        "scope": "all",
                        "page_transition": True,
                        "from_page": active_page,
                        "to_page": active_page + 1,
                        "page_id": f"page_{active_page + 1}",
                        "transition_id": "page_" + uuid.uuid4().hex[:24],
                        "reason": "visual_full",
                        # Persist the workspace origin with the allocation so the
                        # client never has to repack (or overlap) history.
                        "world_origin_x": layout.world_origin_for_new_workspace(document),
                    },
                    source=BoardEventSource.SYSTEM,
                    animate=False,
                )
                document = await self._board.reconstruct_document(db, lesson_id)
                manager = layout.BlackboardLayoutManager(document)
                try:
                    _, region_rect = manager.find_region_for_visual(
                        width=RESERVED_DRAWING_WIDTH,
                        height=RESERVED_DRAWING_HEIGHT,
                        preferred=preferred_region,
                    )
                except layout.LayoutNoSpaceError as exc2:
                    raise IntentHandlingError(str(exc2), code=exc2.code, retryable=True) from None
            region = (region_rect.x, region_rect.y, region_rect.w, region_rect.h)

        result = await self.emit_complete_plan(
            db,
            lesson_id,
            IntentContext(
                board_summary=board_summary,
                lesson_state=lesson_state,
                transcript=transcript,
                intent=intent,
                focus=focus,
                region_hint=str(region_hint) if region_hint else None,
            ),
            source=source,
            animate=animate,
            region=region,
            context_payload={
                "topic": lesson_state.get("topic"),
                "subject": lesson_state.get("subject"),
                "current_concept": lesson_state.get("current_concept")
                or lesson_state.get("current_concept_title"),
                "region": region_hint or "full",
                "intent": intent,
            },
        )

        logger.info(
            "board_director total_ms=%.1f lesson=%s", (time.perf_counter() - t_model) * 1000, lesson_id
        )
        logger.info(
            "board_intent completed lesson=%s elements=%d duration_ms=%d",
            lesson_id,
            result.get("element_count", 0),
            result.get("duration_ms", 0),
        )
        return result

    async def emit_complete_plan(
        self,
        db: AsyncSession,
        lesson_id: str,
        context: IntentContext,
        *,
        source: str,
        animate: bool,
        region: tuple[float, float, float, float],
        context_payload: dict[str, Any],
        is_stale: Callable[[], bool] | None = None,
        authored_plan: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate ONE complete illustration and publish one ``draw_plan`` event.

        The text model is asked for the whole plan in a single response: no
        batches, no staged reveals, no cue phrases. Callers run this in a
        background task so the realtime teacher can keep speaking while the
        text model works. ``is_stale`` is consulted before every write so a
        late result from a superseded turn/lease can never draw on the board.

        ``authored_plan`` (realtime model-authored, pre-validated by the
        caller) skips the Board Director LLM round-trip entirely: the plan
        is re-validated locally and published immediately, so the client
        renders the diagram at tool-call time instead of seconds later.
        """
        request_id = f"draw_{_intent_key(context.intent)[:16] or 'drawing'}"
        region_payload = {
            "x": region[0],
            "y": region[1],
            "w": region[2],
            "h": region[3],
        }
        await self._board.publish_transient(
            lesson_id,
            EVENT_DRAWING_REQUESTED,
            {
                "request_id": request_id,
                "region": region_payload,
                "intent": context.intent[:200],
                "focus": context.focus,
            },
        )

        if authored_plan is not None:
            # Instant client-rendered path: validate locally (repair=True
            # mirrors director handling) and publish; no text-model call.
            try:
                plan_payload = validate_drawing_plan(authored_plan, repair=True)
            except IntentHandlingError as exc:
                await self._emit_drawing_failed(
                    lesson_id, request_id, None, message=exc.message
                )
                raise
            logger.info(
                "authored drawing plan published lesson=%s request=%s elements=%s",
                lesson_id, request_id,
                len(plan_payload.get("elements", [])) if isinstance(plan_payload, dict) else None,
            )
        else:
            plan_payload, error = await self._generate_plan(context)
            if error is not None:
                await self._emit_drawing_failed(
                    lesson_id, request_id, None, message=error.message
                )
                raise error
        if is_stale is not None and is_stale():
            await self._emit_drawing_cancelled(lesson_id, request_id, None)
            raise IntentHandlingError(
                "drawing request was superseded", code="stale_drawing", retryable=False
            )

        # One complete illustration: every element visible immediately.
        # Reveal cues are meaningless without stages; keep genuine highlight
        # triggers (pulse/underline/...) so meaningful parts can be accentuated.
        accepted_triggers = [
            dict(trigger)
            for trigger in (plan_payload.get("triggers") or [])
            if isinstance(trigger, dict)
            and str(trigger.get("action") or "").strip().lower() != "reveal"
        ]
        complete = dict(plan_payload)
        complete.pop("stages", None)
        complete.pop("triggers", None)
        elements = complete.get("elements")
        if isinstance(elements, list):
            for element in elements:
                if isinstance(element, dict):
                    element["stage"] = 1
                    element["duration_ms"] = MIN_DURATION_MS
                    element["delay_ms"] = 0
        complete.update(
            {
                "protocol": "clasrum.drawing",
                "version": 1,
                "title": plan_payload.get("title") or "Lesson illustration",
                "context": context_payload,
                "region": region_payload,
                "request_id": request_id,
                "complete": True,
            }
        )
        fitted = fit_plan_to_region(complete, region)

        async with layout.board_layout_lock(lesson_id):
            if is_stale is not None and is_stale():
                await self._emit_drawing_cancelled(lesson_id, request_id, None)
                raise IntentHandlingError(
                    "drawing request was superseded", code="stale_drawing", retryable=False
                )
            try:
                document = await self._board.reconstruct_document(db, lesson_id)
            except Exception:
                document = {"elements": [], "last_sequence": 0}
            duplicate = duplicate_plan_result(document, context.intent)
            if duplicate is not None:
                return duplicate
            record = await self._append_visual_event(
                db,
                lesson_id,
                "draw_plan",
                fitted,
                source=source,
                # The illustration is complete on arrival: no chalk-writing or
                # staged reveal animation on the client.
                animate=False,
                event_id=f"{request_id}_event",
            )

        id_map = {
            str(element.get("id")): record.element_id
            for element in (fitted.get("elements") or [])
            if isinstance(element, dict) and element.get("id")
        }
        registered_triggers = await self._register_triggers(
            db,
            lesson_id,
            {"triggers": accepted_triggers, "stages": []},
            id_map,
            record.element_id,
        )
        logger.info(
            "complete drawing published lesson=%s request=%s elements=%d",
            lesson_id,
            request_id,
            len(fitted.get("elements") or []),
        )
        return {
            "ok": True,
            "intent": context.intent,
            "event_id": record.event_id,
            "sequence": record.sequence,
            "element_id": record.element_id,
            "plan": {
                "title": complete.get("title"),
                "element_count": len(fitted.get("elements") or []),
                "complete": True,
            },
            "focus": self._resolve_focus({"focus": fitted.get("focus") or {}}, id_map),
            "triggers_registered": registered_triggers,
            "cue_phrases": [],
        }

    async def emit_svg_illustration(
        self,
        db: AsyncSession,
        lesson_id: str,
        context: IntentContext,
        *,
        source: str,
        animate: bool,
        region: tuple[float, float, float, float],
        context_payload: dict[str, Any],
        is_stale: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Generate an SVG illustration from the text model and publish it."""
        t_total = time.perf_counter()
        request_id = f"svg_{_intent_key(context.intent)[:16] or 'drawing'}"
        region_payload = {
            "x": region[0], "y": region[1], "w": region[2], "h": region[3],
        }
        await self._board.publish_transient(
            lesson_id,
            EVENT_DRAWING_REQUESTED,
            {
                "request_id": request_id,
                "region": region_payload,
                "intent": context.intent[:200],
                "focus": context.focus,
                "format": "svg",
                "message": "I'm preparing a detailed illustration for you — please relax while it appears.",
            },
        )

        svg = ""
        title = "Lesson illustration"
        feedback = ""
        model_ms = 0.0
        sanitize_ms = 0.0
        attempts = 0
        # One call on the happy path; a single repair only if SVG sanitization fails.
        for attempt in range(SVG_VALIDATION_RETRIES + 1):
            attempts = attempt + 1
            try:
                t_model = time.perf_counter()
                raw = await call_svg_director(context, context.intent, feedback=feedback)
                model_ms += (time.perf_counter() - t_model) * 1000
                t_sanitize = time.perf_counter()
                svg = sanitize_svg(_svg_source_from_model(raw))
                sanitize_ms += (time.perf_counter() - t_sanitize) * 1000
                if isinstance(raw, Mapping) and isinstance(raw.get("title"), str):
                    title = raw["title"].strip()[:200] or title
                logger.info(
                    "illustration.svg.model_ok lesson=%s request=%s attempt=%s model_ms=%.1f sanitize_ms=%.1f svg_bytes=%d",
                    lesson_id, request_id, attempts, model_ms, sanitize_ms, len(svg.encode("utf-8")),
                )
                break
            except (IntentHandlingError, ValueError) as exc:
                if attempt >= MAX_VALIDATION_RETRIES:
                    logger.warning(
                        "illustration.svg.failed lesson=%s request=%s attempts=%s model_ms=%.1f sanitize_ms=%.1f error=%s",
                        lesson_id, request_id, attempts, model_ms, sanitize_ms, exc,
                    )
                    await self._emit_drawing_failed(
                        lesson_id, request_id, None, message=str(exc)
                    )
                    if isinstance(exc, IntentHandlingError):
                        raise
                    raise IntentHandlingError(str(exc), code="invalid_arguments", retryable=True) from None
                feedback = str(exc)[:400]
                logger.warning(
                    "illustration.svg.retry lesson=%s request=%s attempt=%s error=%s",
                    lesson_id, request_id, attempts, feedback,
                )

        if is_stale is not None and is_stale():
            await self._emit_drawing_cancelled(lesson_id, request_id, None)
            raise IntentHandlingError(
                "illustration request was superseded", code="stale_drawing", retryable=False
            )

        t_persist = time.perf_counter()
        async with layout.board_layout_lock(lesson_id):
            if is_stale is not None and is_stale():
                await self._emit_drawing_cancelled(lesson_id, request_id, None)
                raise IntentHandlingError(
                    "illustration request was superseded", code="stale_drawing", retryable=False
                )
            record = await self._append_visual_event(
                db,
                lesson_id,
                EVENT_SVG_ILLUSTRATION,
                {
                    "svg": svg,
                    "title": title,
                    "context": context_payload,
                    "region": region_payload,
                    "position": {"x": region[0], "y": region[1]},
                    "size": {"w": region[2], "h": region[3]},
                    "request_id": request_id,
                    "format": "svg",
                    "complete": True,
                },
                source=source,
                animate=False,
                event_id=f"{request_id}_event",
            )
        persist_ms = (time.perf_counter() - t_persist) * 1000
        total_ms = (time.perf_counter() - t_total) * 1000
        logger.info(
            "illustration.svg.published lesson=%s request=%s bytes=%d attempts=%s model_ms=%.1f sanitize_ms=%.1f persist_ms=%.1f total_ms=%.1f",
            lesson_id, request_id, len(svg.encode("utf-8")), attempts, model_ms, sanitize_ms, persist_ms, total_ms,
        )
        return {
            "ok": True,
            "intent": context.intent,
            "event_id": record.event_id,
            "sequence": record.sequence,
            "element_id": record.element_id,
            "format": "svg",
            "svg_illustration": True,
            "plan": {"title": title, "element_count": 1, "complete": True},
            "cue_phrases": [],
        }

    async def _append_visual_event(
        self,
        db: AsyncSession,
        lesson_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        source: str,
        animate: bool,
        event_id: str,
    ) -> BoardEventRecord:
        """Append a positioned visual, allocating the next workspace if full.

        The drawing region is reserved before generation, so a concurrent
        write can claim it in between and the commit-time guard reports
        ``no_board_space``. The correct continuation is the next workspace to
        the right (history is never cleared), not dropping the illustration.
        """
        try:
            return await self._board.append_event(
                db,
                lesson_id,
                event_type,
                payload,
                source=source,
                animate=animate,
                event_id=event_id,
            )
        except BoardValidationError as exc:
            if exc.code != "no_board_space":
                raise
            document = await self._board.reconstruct_document(db, lesson_id)
            active_page = int(document.get("active_page") or 0)
            await self._board.append_event(
                db,
                lesson_id,
                EVENT_CLEAR,
                {
                    "scope": "all",
                    "page_transition": True,
                    "from_page": active_page,
                    "to_page": active_page + 1,
                    "page_id": f"page_{active_page + 1}",
                    "transition_id": "page_" + uuid.uuid4().hex[:24],
                    "reason": "visual_full",
                    "world_origin_x": layout.world_origin_for_new_workspace(document),
                },
                source=BoardEventSource.SYSTEM,
                animate=False,
            )
            return await self._board.append_event(
                db,
                lesson_id,
                event_type,
                payload,
                source=source,
                animate=animate,
                event_id=event_id,
            )

    async def _emit_drawing_failed(
        self, lesson_id: str, request_id: str, record: Any, *, message: str
    ) -> None:
        try:
            await self._board.publish_transient(
                lesson_id,
                EVENT_DRAWING_FAILED,
                {
                    "request_id": request_id,
                    "element_id": getattr(record, "element_id", None),
                    "message": message,
                },
            )
        except Exception:  # pragma: no cover - defensive
            logger.warning("drawing_failed publish failed lesson=%s", lesson_id, exc_info=True)

    async def _emit_drawing_cancelled(
        self, lesson_id: str, request_id: str, record: Any
    ) -> None:
        try:
            await asyncio.shield(
                self._board.publish_transient(
                    lesson_id,
                    EVENT_DRAWING_CANCELLED,
                    {
                        "request_id": request_id,
                        "element_id": getattr(record, "element_id", None),
                    },
                )
            )
        except Exception:  # pragma: no cover - defensive
            logger.warning("drawing_cancelled publish failed lesson=%s", lesson_id, exc_info=True)

    async def _generate_plan(
        self,
        context: IntentContext,
    ) -> tuple[dict[str, Any] | None, IntentHandlingError | None]:
        """Call the model and validate; one bounded correction retry on failure.

        Returns ``(plan_payload, None)`` on success or ``(None, error)``.
        """
        last_error: IntentHandlingError | None = None
        feedback = ""
        for attempt in range(MAX_VALIDATION_RETRIES + 1):
            attempt_context = context
            if feedback:
                attempt_context = IntentContext(
                    board_summary=context.board_summary,
                    lesson_state=context.lesson_state,
                    transcript=context.transcript,
                    intent=(
                        f"{context.intent}\n\nYour previous attempt was rejected by the "
                        f"drawing protocol validator: {feedback} Produce a corrected plan."
                    ),
                    focus=context.focus,
                    region_hint=context.region_hint,
                )
            try:
                raw_plan = await call_board_director(attempt_context)
            except IntentHandlingError as exc:
                # Transport/model failures are not corrected by re-prompting.
                return None, exc
            try:
                validated = validate_drawing_plan(raw_plan, repair=True)
                logger.info(
                    "drawing plan validation_result ok=true attempt=%d elements=%s stages=%s",
                    attempt + 1,
                    len(validated.get("elements", [])) if isinstance(validated, dict) else None,
                    len(validated.get("stages", [])) if isinstance(validated, dict) else None,
                )
                return validated, None
            except IntentHandlingError as exc:
                last_error = exc
                feedback = str(exc.message)[:400]
                logger.warning(
                    "drawing plan validation_result ok=false attempt=%d code=%s message=%s",
                    attempt + 1,
                    exc.code,
                    feedback,
                )
        return None, last_error

    async def _register_triggers(
        self,
        db: AsyncSession,
        lesson_id: str,
        plan_payload: dict[str, Any],
        id_map: dict[str, str],
        plan_element_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Register transcript triggers declared by the plan (best-effort)."""
        trigger_system = self._trigger_system
        if trigger_system is None:
            return []
        registered: list[dict[str, Any]] = []
        raw_triggers = plan_payload.get("triggers")
        if not isinstance(raw_triggers, list):
            return []
        duration_by_id = {
            str(element.get("id")): element.get("duration_ms")
            for element in (plan_payload.get("elements") or [])
            if isinstance(element, dict) and element.get("id")
        }
        raw_stage_members: dict[int, list[str]] = {}
        stage_targets: dict[int, list[str]] = {}
        for raw_stage in plan_payload.get("stages", []) or []:
            if not isinstance(raw_stage, dict):
                continue
            try:
                stage_num = int(raw_stage.get("stage"))
            except (TypeError, ValueError):
                continue
            raw_ids = [str(item) for item in (raw_stage.get("element_ids") or [])]
            raw_stage_members[stage_num] = raw_ids
            stage_targets[stage_num] = [
                id_map.get(item, item) for item in raw_ids
            ]
        seen: set[tuple[str, str]] = set()
        for raw in raw_triggers:
            if not isinstance(raw, dict):
                continue
            phrase = str(raw.get("phrase") or "").strip()
            target = str(raw.get("target") or "").strip()
            action = str(raw.get("action") or "highlight").strip().lower()
            if not phrase or not target or action not in SUPPORTED_TRIGGER_ACTIONS:
                continue
            key = (phrase.lower(), target)
            if key in seen:
                continue
            seen.add(key)

            payload: dict[str, Any] = {}
            real_target = id_map.get(target, target)
            if action == "reveal":
                stage_match = re.search(r"\d+", target)
                try:
                    stage_num = int(raw.get("stage") or (stage_match.group(0) if stage_match else 0))
                except (TypeError, ValueError):
                    continue
                if stage_num <= 0:
                    continue
                target_ids = stage_targets.get(stage_num) or (
                    [real_target] if real_target else []
                )
                if not target_ids:
                    continue
                real_target = f"stage_{stage_num}"
                payload = {
                    "stage": stage_num,
                    "target_ids": target_ids[:20],
                    "plan_element_id": plan_element_id,
                }
                raw_duration = raw.get("duration_ms")
                stage_durations = [
                    int(duration_by_id[item])
                    for item in raw_stage_members.get(stage_num, [])
                    if duration_by_id.get(item) is not None
                ]
                if raw_duration is not None:
                    payload["duration_ms"] = raw_duration
                elif stage_durations:
                    payload["duration_ms"] = min(6000, max(600, max(stage_durations)))
            try:
                cooldown_ms = int(raw.get("cooldown_ms"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                cooldown_ms = DEFAULT_COOLDOWN_MS
            max_fires = raw.get("max_fires")
            try:
                tid = trigger_system.register_trigger(
                    lesson_id,
                    phrase,
                    real_target,
                    action,
                    cooldown_ms=cooldown_ms,
                    max_fires=max_fires,
                    payload=payload,
                )
                registered.append(
                    {
                        "trigger_id": tid,
                        "phrase": phrase,
                        "target_id": real_target,
                        "action": action,
                        "cooldown_ms": cooldown_ms,
                        **payload,
                    }
                )
            except ValueError as exc:
                logger.warning(
                    "board_intent trigger registration failed lesson=%s: %s", lesson_id, exc
                )
        return registered

    @staticmethod
    def _resolve_focus(plan_payload: dict[str, Any], id_map: dict[str, str]) -> dict[str, Any]:
        focus = plan_payload.get("focus") if isinstance(plan_payload.get("focus"), dict) else {}
        target_ids = focus.get("target_ids")
        remapped = [id_map.get(str(t), str(t)) for t in target_ids] if isinstance(target_ids, list) else []
        return {
            "target_ids": remapped,
            "priority": str(focus.get("priority") or "normal"),
        }


__all__ = [
    "BoardIntentHandler",
    "IntentContext",
    "IntentHandlingError",
    "call_board_director",
    "fetch_lesson_context",
    "fetch_recent_transcript",
    "fit_plan_to_region",
    "summarize_board",
    "validate_drawing_plan",
]
