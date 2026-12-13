"""OpenAI-compatible chat for MiniGPT (text model; no secrets in prompts).

Uses the same Qwen-compatible endpoint + model settings as notes/flashcards
(``notes_base_url`` / ``notes_model`` / ``effective_notes_api_key``). When no
key is configured or the model call fails, an honest deterministic fallback is
returned so the conversation is never a dead end — clearly marked, never a
mock of a model response.
"""
from __future__ import annotations

import base64
import io
import json
import logging
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

#: MiniGPT text replies never run in thinking mode: streamed answers must
#: start immediately, with no reasoning preamble or <think> delays.
MINIGPT_ENABLE_THINKING = False

#: Images sent to the vision model per turn (matches the client picker cap
#: in practice; bounds payload size on multi-image turns).
MAX_IMAGE_ATTACHMENTS = 4
#: Raw upload ceiling for one image before transcode/skip.
_MAX_IMAGE_BYTES = 10 * 1024 * 1024


def _chat_payload(
    settings: Settings, messages: list[dict[str, Any]], *, stream: bool = False
) -> dict[str, Any]:
    """One payload builder for every MiniGPT text call (thinking always off)."""
    payload: dict[str, Any] = {
        "model": settings.notes_model,
        "temperature": 0.4,
        "messages": messages,
        # qwen3.7-flash thinking mode off: faster first token, no
        # reasoning_content stream, answers only.
        "enable_thinking": MINIGPT_ENABLE_THINKING,
    }
    if stream:
        payload["stream"] = True
    return payload

ASSESSMENT_OPEN = "<assessment>"
ASSESSMENT_CLOSE = "</assessment>"


def _is_image_attachment(a: Any) -> bool:
    if not isinstance(a, dict):
        return False
    url = str(a.get("url") or "")
    if not url:
        return False
    if url.startswith("data:image/"):
        return True
    if str(a.get("mime_type") or "").startswith("image/"):
        return True
    return str(a.get("kind") or "") == "image"


def _content_parts(text: str, attachments: list[dict[str, Any]] | None) -> str | list[dict[str, Any]]:
    images = [a for a in (attachments or []) if _is_image_attachment(a)]
    if not images:
        return text
    # An image-only turn still needs a text part the vision model can act on.
    prompt_text = text if text.strip() else (
        "Please look at the attached image(s) and help me with what they show."
    )
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for img in images[:MAX_IMAGE_ATTACHMENTS]:
        parts.append({"type": "image_url", "image_url": {"url": str(img["url"])}})
    return parts


def _image_bytes_to_data_url(raw: bytes) -> str | None:
    """Transcode raw image bytes to a bounded JPEG data URL for the model.

    Mirrors the learning-context normalization: EXIF transpose, alpha
    composited on white, RGB, longest side 1280, JPEG q82. Any decodable
    upload (png/webp/gif/heic-via-pillow…) becomes one model-safe image.
    """
    if not raw or len(raw) > _MAX_IMAGE_BYTES:
        return None
    try:
        from PIL import Image, ImageOps

        image = Image.open(io.BytesIO(raw))
        image.load()
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        ):
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.thumbnail((1280, 1280))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=82)
        encoded = base64.b64encode(out.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"
    except Exception:
        return None


async def resolve_image_attachments(
    db: Any,
    student_id: str,
    attachments: list[dict[str, Any]] | None,
    *,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Make image attachments model-ready without persisting data URLs.

    Client uploads land in the uploads table and the wire carries only a
    relative ``/api/v1/uploads/<id>`` URL — Qwen's servers cannot fetch
    that. Owned uploads are read back, transcoded to bounded JPEG data
    URLs, and substituted for the model call only. ``data:`` URLs pass
    through transcoded; public ``http(s)`` URLs pass through as-is.
    Foreign/missing/unreadable images are dropped (logged), never
    guessed at, so one bad attachment cannot fail the whole reply.
    """
    resolved: list[dict[str, Any]] = []
    for a in attachments or []:
        if not _is_image_attachment(a):
            if isinstance(a, dict):
                resolved.append(dict(a))
            continue
        url = str(a.get("url") or "")
        if url.startswith("data:image/"):
            header, _, payload = url.partition(",")
            try:
                raw = base64.b64decode("".join(payload.split()))
            except Exception:
                logger.warning("MiniGPT image attachment has invalid base64; skipping")
                continue
            data_url = _image_bytes_to_data_url(raw)
            if data_url is None:
                logger.warning("MiniGPT image attachment could not be transcoded; skipping")
                continue
            resolved.append({**a, "url": data_url, "mime_type": "image/jpeg"})
            continue
        if url.startswith(("http://", "https://")):
            resolved.append(dict(a))
            continue

        upload_id = str(a.get("id") or "")
        if not upload_id and "/uploads/" in url:
            upload_id = url.rstrip("/").rsplit("/", 1)[-1]
        if not upload_id:
            logger.warning("MiniGPT image attachment without upload id/url; skipping")
            continue
        from app.db.models import Upload

        upload = await db.get(Upload, upload_id)
        if upload is None or upload.student_id != student_id:
            logger.warning("MiniGPT image attachment not owned/found; skipping")
            continue
        root = Path(settings.media_root or "data/uploads").resolve()
        dest = Path(upload.storage_path).resolve()
        if root != dest.parent and root not in dest.parents:
            logger.warning("MiniGPT image attachment outside media root; skipping")
            continue
        if not dest.is_file():
            logger.warning("MiniGPT image attachment file missing; skipping")
            continue
        try:
            raw = dest.read_bytes()
        except OSError:
            logger.warning("MiniGPT image attachment unreadable; skipping", exc_info=True)
            continue
        data_url = _image_bytes_to_data_url(raw)
        if data_url is None:
            logger.warning("MiniGPT image attachment could not be transcoded; skipping")
            continue
        resolved.append(
            {
                **a,
                "id": upload.id,
                "name": upload.filename,
                "mime_type": "image/jpeg",
                "url": data_url,
            }
        )
    return resolved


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
                json=_chat_payload(settings, messages),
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
                json=_chat_payload(settings, messages, stream=True),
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
                        # Only visible content is streamed. With thinking
                        # off the model sends no reasoning delta; if a
                        # provider still emits `reasoning_content`, it is
                        # deliberately never yielded to the client.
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
