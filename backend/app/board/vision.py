from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


async def describe_board_snapshot(
    settings: Settings,
    *,
    image_base64: str,
    lesson_topic: str | None = None,
) -> str | None:
    """Describe a student's board drawing/writing from a snapshot image.

    Called ONLY when the student finishes a draw/write action and the client
    sends a board snapshot. Returns a short text description, or None on failure.
    """
    api_key = (settings.board_vision_api_key or settings.qwen_api_key or "").strip()
    if not api_key:
        logger.warning("board vision skipped: no API key configured")
        return None

    model = (settings.board_vision_model or "qwen3-vl-plus").strip()
    base_url = (settings.board_vision_base_url or settings.qwen_flash_base_url).rstrip("/")
    url = f"{base_url}/chat/completions"

    # Client sends raw base64 PNG.
    image_b64 = image_base64.strip()
    if image_b64.startswith("data:"):
        image_url = image_b64
    else:
        image_url = f"data:image/png;base64,{image_b64}"

    topic = (lesson_topic or "the current lesson").strip()
    prompt = (
        "You are helping a live tutor understand a student's whiteboard. "
        "Look at this board snapshot and describe ONLY what the student drew or wrote. "
        "If there is handwriting, transcribe it as accurately as you can. "
        "If there are drawings/shapes/diagrams, describe them clearly and simply. "
        "If the board is empty or unclear, say so briefly. "
        f"Lesson topic: {topic}. "
        "Return a concise plain-text description (max 120 words)."
    )

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": image_url},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "max_tokens": int(settings.board_vision_max_tokens),
        "temperature": 0.1,
    }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=float(settings.board_vision_timeout_seconds)) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        logger.exception("board vision request failed model=%s", model)
        return None

    try:
        choices = data.get("choices") or []
        message = (choices[0] or {}).get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    parts.append(str(part.get("text") or ""))
            text = "".join(parts).strip()
        else:
            text = ""
        return text or None
    except Exception:
        logger.exception("board vision parse failed model=%s", model)
        return None
