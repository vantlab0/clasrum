"""Prompts for the Qwen 3.7 Flash SVG illustration service (DRAW)."""
from __future__ import annotations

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

_STYLE_NOTES = {
    "educational_freehand": (
        "Style: freehand teacher sketch. Slightly organic strokes, as if drawn live in chalk."
    ),
    "semi_realistic": (
        "Style: semi-realistic educational illustration. Recognisable objects with clean "
        "shading-free outlines, still readable at a glance on a dark board."
    ),
    "diagram": (
        "Style: clean instructional diagram. Precise boxes, arrows and labels; no decorative "
        "sketching."
    ),
}


def draw_user_prompt(
    *,
    concept: str,
    instruction: str,
    labels: list[str],
    complexity: str,
    visual_style: str = "educational_freehand",
    title: str | None = None,
    existing_titles: list[str] | None = None,
) -> str:
    parts = [
        f"Concept: {concept}",
        f"Draw: {instruction}",
        f"Complexity: {complexity}",
        _STYLE_NOTES.get(visual_style, _STYLE_NOTES["educational_freehand"]),
    ]
    if title:
        parts.append(f"Illustration title (may be omitted from the SVG): {title}")
    if labels:
        parts.append("Must include these labels (spelled exactly): " + ", ".join(labels))
    if existing_titles:
        parts.append(
            "The board already shows: "
            + "; ".join(existing_titles[:8])
            + ". Do not repeat them."
        )
    parts.append("Return ONLY the SVG document.")
    return "\n".join(parts)


def correction_prompt(previous_svg: str, error: str) -> str:
    return (
        "Your previous SVG was rejected by the validator.\n"
        f"Validator error: {error}\n"
        "Return ONE corrected complete SVG document that fixes this error. "
        "No prose, no markdown fence.\n\n"
        "Previous attempt (truncated):\n" + previous_svg[:6000]
    )


__all__ = ["DRAW_SYSTEM_PROMPT", "correction_prompt", "draw_user_prompt"]
