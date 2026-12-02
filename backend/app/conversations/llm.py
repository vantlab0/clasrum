"""OpenAI-compatible chat for MiniGPT (text model; no secrets in prompts).

Uses the same Qwen-compatible endpoint + model settings as notes/flashcards
(``notes_base_url`` / ``notes_model`` / ``effective_notes_api_key``). When no
key is configured or the model call fails, an honest deterministic fallback is
returned so the conversation is never a dead end — clearly marked, never a
mock of a model response.
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

ASSESSMENT_OPEN = "<assessment>"
ASSESSMENT_CLOSE = "</assessment>"


def _content_parts(text: str, attachments: list[dict[str, Any]] | None) -> str | list[dict[str, Any]]:
    images = [
        a for a in (attachments or [])
        if isinstance(a, dict) and str(a.get("mime_type", "")).startswith("image/")
        and a.get("url")
    ]
    if not images:
        return text
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for img in images[:4]:
        parts.append({"type": "image_url", "image_url": {"url": img["url"]}})
    return parts


def build_messages(
    *,
    system_prompt: str,
    history: list[dict[str, Any]],
    user_message: str,
    attachments: list[dict[str, Any]] | None = None,
    max_history: int = 40,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for turn in history[-max_history:]:
        role = turn.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = turn.get("content") or ""
        if not isinstance(content, str) or not content.strip():
            continue
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": _content_parts(user_message, attachments)})
    return messages


def _endpoint(settings: Settings) -> str:
    return settings.notes_base_url.rstrip("/") + "/chat/completions"


def _key(settings: Settings) -> str:
    return settings.effective_notes_api_key


async def generate_reply(
    *,
    settings: Settings,
    system_prompt: str,
    history: list[dict[str, Any]],
    user_message: str,
    attachments: list[dict[str, Any]] | None = None,
) -> str:
    """Full (non-streaming) reply. Honest fallback when no model is configured."""
    key = _key(settings)
    if not key:
        return _offline_fallback(user_message)
    messages = build_messages(
        system_prompt=system_prompt, history=history,
        user_message=user_message, attachments=attachments,
    )
    try:
        async with httpx.AsyncClient(timeout=settings.notes_timeout_seconds) as client:
            response = await client.post(
                _endpoint(settings),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.notes_model, "temperature": 0.4, "messages": messages},
            )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty content")
        return content
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("MiniGPT model call failed; using honest fallback: %s", exc)
        return _offline_fallback(user_message)


async def stream_reply(
    *,
    settings: Settings,
    system_prompt: str,
    history: list[dict[str, Any]],
    user_message: str,
    attachments: list[dict[str, Any]] | None = None,
) -> AsyncIterator[str]:
    """Yield token deltas. On no key/failure, yield honest fallback once."""
    key = _key(settings)
    if not key:
        yield _offline_fallback(user_message)
        return
    messages = build_messages(
        system_prompt=system_prompt, history=history,
        user_message=user_message, attachments=attachments,
    )
    produced = False
    try:
        async with httpx.AsyncClient(timeout=settings.notes_timeout_seconds) as client:
            async with client.stream(
                "POST",
                _endpoint(settings),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.notes_model, "temperature": 0.4, "messages": messages, "stream": True},
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                        delta = chunk["choices"][0].get("delta", {}).get("content")
                    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                        continue
                    if isinstance(delta, str) and delta:
                        produced = True
                        yield delta
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("MiniGPT streaming failed; honest fallback: %s", exc)
        if not produced:
            yield _offline_fallback(user_message)
        return
    if not produced:
        yield _offline_fallback(user_message)


def strip_assessment_block(text: str) -> tuple[str, dict[str, Any] | None]:
    """Remove a hidden <assessment> block from a reply; return (clean, parsed)."""
    assessment: dict[str, Any] | None = None
    clean = text
    start = text.find(ASSESSMENT_OPEN)
    if start != -1:
        end = text.find(ASSESSMENT_CLOSE, start)
        raw = text[start + len(ASSESSMENT_OPEN): end if end != -1 else len(text)]
        clean = (text[:start] + (text[end + len(ASSESSMENT_CLOSE):] if end != -1 else "")).rstrip()
        try:
            parsed = json.loads(raw.strip())
            if isinstance(parsed, dict):
                assessment = parsed
        except json.JSONDecodeError:
            assessment = None
    return clean.strip(), assessment


def _offline_fallback(user_message: str) -> str:
    """Honest, non-mock fallback when no language model is configured."""
    snippet = user_message.strip().replace("\n", " ")[:120]
    return (
        "I can't reach a language model right now, so I can't give you a full "
        "answer. Your message has been saved. "
        + (f"You said: \"{snippet}\". " if snippet else "")
        + "Please try again in a moment."
    )
