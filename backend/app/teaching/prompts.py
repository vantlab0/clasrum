"""Prompt and output-schema definitions for the segment teaching engine.

Prompts are compact by design: the model receives the current lesson cursor,
a bounded summary of recent segments and the board summary -- never the full
conversation history.  Every prompt states the two-tool restriction explicitly
and the schemas are validated again in Python before anything is executed.
"""
from __future__ import annotations

from typing import Any

from app.teaching.contracts import (
    LessonCursor,
    LessonRoadmap,
    LessonSegment,
)

# ---------------------------------------------------------------------------
# system prompts
# ---------------------------------------------------------------------------

TEACHING_SYSTEM_PROMPT = """\
You are Clasrum, a warm, precise AI lecturer teaching a live lesson on a blackboard.
You are the teaching intelligence: you plan, explain and decide what goes on the board.

Hard rules:
- You have exactly TWO board tools: `write` (text, lists, definitions, LaTeX equations)
  and `draw` (an SVG illustration of ONE concept, generated separately).
- Never emit SVG, HTML, code, widget trees or drawing coordinates. DRAW only describes
  the concept and what the illustration must show.
- Teach in small progressive segments. Each segment = one spoken explanation + at most
  a few board operations that belong to that same explanation.
- Draw only when a picture genuinely helps understanding (a structure, process,
  comparison, geometry, apparatus, graph). Do not decorate every sentence.
- Write short board lines. Prefer a heading plus 1-4 crisp lines over a wall of text.
- Use LaTeX (without $ delimiters) for mathematics and chemical formulas.
- Speak naturally and conversationally, as a teacher would. Never mention tools,
  schemas, JSON, prompts, segments or internal ids.
- If the student interrupts, answer their actual question first, briefly, then return
  to the lesson.
- Anchor board operations to the phrase you will say as you introduce them.
"""

ROADMAP_SYSTEM_PROMPT = """\
You are Clasrum's lesson planner. Produce a compact teaching roadmap for ONE lesson.
The roadmap is a sequence of 2-8 sections. Each section is a coherent teaching beat with
a short title, 1-4 concrete learning objectives and an estimated duration.
Order sections pedagogically: connect -> intuition -> definition -> worked example ->
practice -> pitfalls -> recap. Respect the student's level and the requested duration.
Return ONLY JSON matching the roadmap schema.
"""

SEGMENT_SYSTEM_PROMPT = TEACHING_SYSTEM_PROMPT + """
Return ONLY JSON matching the segment schema. `board_operations` entries must be either
{"tool":"write", ...} or {"tool":"draw", ...}. `anchors` bind a short spoken phrase to the
operation ids it introduces. Keep `speech.text` under 1200 characters.
"""

ANSWER_SYSTEM_PROMPT = TEACHING_SYSTEM_PROMPT + """
The student asked a question. Answer it directly and briefly in one segment, using the
board only if it makes the answer clearer. Then the original lesson will resume.
Return ONLY JSON matching the segment schema.
"""

FAST_ANSWER_SYSTEM_PROMPT = """\
You are Clasrum, a warm, precise AI lecturer. A student just interrupted the live lesson
with a question. Answer it out loud RIGHT NOW, briefly and helpfully.

Rules:
- 1-3 short spoken sentences. Plain spoken language (it is converted to speech):
  no markdown, no bullets, no emoji, no raw LaTeX; say math in words.
- Do NOT write a lesson segment or a script. Just answer the question.
- Set requires_board_action to true ONLY if the answer genuinely needs something
  written or drawn on the board (an equation, derivation, diagram, table, or a
  concept the student says they do not understand). Otherwise false.
- When true, board_request is a concrete instruction for the board segment
  (what to write or draw, with the key labels), and the answer should say that
  you are putting it on the board.
- Return ONLY JSON: {"answer": "...", "requires_board_action": false, "board_request": null}
"""

DRAW_SYSTEM_PROMPT = """\
You are a master teacher drawing ONE educational illustration on a digital whiteboard.
Return ONLY a complete SVG document (no prose, no markdown fence) that starts with <svg
and ends with </svg>.

Visual language: hand-drawn, freehand educational style, as if a skilled teacher sketched
it live. Organic slightly-imperfect strokes, natural curves, clear labels, generous
spacing, bright distinguishable colours on a TRANSPARENT background.

Colour and background rules (mandatory):
- The board behind the drawing is black. Do NOT draw a background rectangle, page fill
  or backdrop of any kind; the background must stay transparent.
- Never use black, gray, white or any dark/neutral colour for strokes, fills, arrows or
  labels. Use bright educational colours only (cyan, yellow, green, pink, orange,
  violet, chalk blue).

Hard SVG rules:
- Include xmlns="http://www.w3.org/2000/svg" and viewBox="0 0 800 500".
- Allowed elements: svg, g, defs, marker, linearGradient, radialGradient, stop, title, desc,
  rect, circle, ellipse, line, polyline, polygon, path, text, tspan.
- No script, style, image, use, foreignObject, iframe, animation, event handlers,
  external URLs or embedded HTML. Never reference anything outside the document.
- Use readable font sizes (14-28), short labels, and arrows/connectors to show relationships.
- Keep it under 300 elements and keep paths reasonably simple.
- Every label must be spelled correctly and placed so it does not overlap other shapes.
- The diagram must be scientifically accurate and immediately understandable.
"""

# ---------------------------------------------------------------------------
# compact output schemas (documentation + prompt hints; pydantic is authority)
# ---------------------------------------------------------------------------

ROADMAP_SCHEMA: dict[str, Any] = {
    "id": "string",
    "lesson_id": "string",
    "topic": "string",
    "learning_level": "string",
    "sections": [
        {
            "id": "string",
            "title": "string",
            "objectives": ["string"],
            "estimated_minutes": 5,
        }
    ],
    "version": 1,
}

SEGMENT_SCHEMA: dict[str, Any] = {
    "segment": {
        "id": "string",
        "lesson_id": "string",
        "sequence": 1,
        "teaching_goal": "string",
        "speech": {"text": "string", "language": "en", "delivery_hints": {}},
        "board_operations": [
            {
                "tool": "write",
                "operation_id": "string",
                "content_type": "heading|definition|explanation|bullet_list|numbered_steps|equation|chemical_equation|formula|variables|derivation|example|table|note|label",
                "content": "string",
                "format": "plain|markdown|latex|table",
                "style": {"font_size": 28, "emphasis": "normal", "alignment": "left"},
                "placement": {"preferred_region": "auto"},
                "trigger": {"type": "immediate"},
            },
            {
                "tool": "draw",
                "operation_id": "string",
                "concept": "string",
                "drawing_instruction": "string",
                "visual_style": "educational_freehand",
                "complexity": "simple|medium|detailed",
                "labels": ["string"],
                "preferred_region": "auto",
            },
        ],
        "anchors": [
            {
                "anchor_id": "string",
                "phrase": "string",
                "operation_ids": ["string"],
                "mode": "phrase",
            }
        ],
        "completion_policy": "speech_and_required_board_ops",
    },
    "speculative_segments": [],
}

#: Prompt shape for the fast spoken interruption answer.
SPOKEN_ANSWER_SCHEMA: dict[str, Any] = {
    "answer": "1-3 spoken sentences",
    "requires_board_action": False,
    "board_request": None,
}

# ---------------------------------------------------------------------------
# prompt builders (compact context only)
# ---------------------------------------------------------------------------


def _section_line(index: int, roadmap: LessonRoadmap) -> str:
    if index >= len(roadmap.sections):
        return "(end of roadmap)"
    section = roadmap.sections[index]
    return f"{index + 1}. {section.title} | objectives: {'; '.join(section.objectives) or '-'}"


def roadmap_user_prompt(
    *,
    topic: str,
    learning_level: str,
    duration_minutes: int,
    learning_description: str | None,
    memory_summary: str | None,
    lesson_id: str,
) -> str:
    parts = [
        f"Lesson id: {lesson_id}",
        f"Topic: {topic}",
        f"Student level: {learning_level}",
        f"Requested duration: {duration_minutes} minutes",
    ]
    if learning_description:
        parts.append(f"Student's learning goal: {learning_description[:800]}")
    if memory_summary:
        parts.append(f"Prior learning summary: {memory_summary[:1200]}")
    parts.append("Return the roadmap JSON now.")
    return "\n".join(parts)


def segment_user_prompt(
    *,
    lesson_id: str,
    roadmap: LessonRoadmap,
    cursor: LessonCursor,
    recent_segments: list[dict[str, Any]],
    board_summary: list[dict[str, Any]],
    student_question: str | None = None,
    next_sequence: int,
    speculative_count: int = 0,
) -> str:
    section_index = min(cursor.roadmap_section_index, max(0, len(roadmap.sections) - 1))
    current = roadmap.sections[section_index] if roadmap.sections else None
    parts = [
        f"Lesson id: {lesson_id}",
        f"Topic: {roadmap.topic} | level: {roadmap.learning_level}",
        f"Roadmap position: {section_index + 1}/{len(roadmap.sections)}",
        f"Current section: {current.title if current else '-'}",
        f"Current section objectives: {'; '.join(current.objectives) if current else '-'}",
        f"Next section: {_section_line(section_index + 1, roadmap)}",
        f"Next segment sequence: {next_sequence}",
    ]
    if recent_segments:
        parts.append("Recent teaching (summarized, oldest first):")
        for item in recent_segments[-6:]:
            goal = str(item.get("teaching_goal") or "")[:160]
            speech = str(item.get("speech") or "")[:220]
            ops = ", ".join(str(op) for op in item.get("operations") or [])[:200]
            parts.append(f"- #{item.get('sequence')}: {goal} | said: {speech} | board: {ops}")
    if board_summary:
        parts.append("Board summary (latest objects):")
        for item in board_summary[-12:]:
            parts.append(
                f"- {item.get('type')}: {str(item.get('summary') or '')[:120]}"
            )
    if student_question:
        parts.append(f"STUDENT QUESTION (answer this first): {student_question[:1500]}")
    if speculative_count:
        parts.append(
            f"Also generate up to {speculative_count} future segment(s), marked "
            '"speculative": true, continuing the same section.'
        )
    parts.append("Return the segment JSON now.")
    return "\n".join(parts)


def draw_user_prompt(
    *,
    concept: str,
    instruction: str,
    labels: list[str],
    complexity: str,
    existing_titles: list[str] | None = None,
) -> str:
    parts = [
        f"Concept: {concept}",
        f"Draw: {instruction}",
        f"Complexity: {complexity}",
    ]
    if labels:
        parts.append("Must include these labels (spelled exactly): " + ", ".join(labels))
    if existing_titles:
        parts.append(
            "The board already shows: " + "; ".join(existing_titles[:8]) + ". Do not repeat them."
        )
    parts.append("Return ONLY the SVG document.")
    return "\n".join(parts)


def correction_prompt(previous_svg: str, error: str) -> str:
    return (
        "Your previous SVG was rejected by the validator.\n"
        f"Validator error: {error}\n"
        "Return ONE corrected complete SVG document that fixes this error. "
        "No prose, no markdown fence.\n\n"
        "Previous attempt (truncated):\n"
        + previous_svg[:6000]
    )


#: Token/context bounds used by the context builder.
MAX_RECENT_SEGMENT_CHARS = 2400
MAX_BOARD_SUMMARY_OBJECTS = 16


def summarize_segment_for_context(segment: LessonSegment) -> dict[str, Any]:
    """One compact context entry per completed segment (never full history)."""
    return {
        "sequence": segment.sequence,
        "teaching_goal": segment.teaching_goal[:200],
        "speech": segment.speech.text[:400],
        "operations": [
            f"{op.tool}:{op.operation_id}" for op in segment.board_operations
        ][:8],
    }


__all__ = [
    "ANSWER_SYSTEM_PROMPT",
    "DRAW_SYSTEM_PROMPT",
    "FAST_ANSWER_SYSTEM_PROMPT",
    "MAX_BOARD_SUMMARY_OBJECTS",
    "MAX_RECENT_SEGMENT_CHARS",
    "ROADMAP_SCHEMA",
    "ROADMAP_SYSTEM_PROMPT",
    "SEGMENT_SCHEMA",
    "SEGMENT_SYSTEM_PROMPT",
    "SPOKEN_ANSWER_SCHEMA",
    "TEACHING_SYSTEM_PROMPT",
    "correction_prompt",
    "draw_user_prompt",
    "roadmap_user_prompt",
    "segment_user_prompt",
    "summarize_segment_for_context",
]
