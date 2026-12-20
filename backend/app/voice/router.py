"""Voice WebSocket router.

* ``GET /api/v1/ws/lessons/{lesson_id}?token=<jwt>``  -- classroom, Grok Live Voice
* ``GET /api/v1/ws/conversations/{conversation_id}/voice?token=<jwt>`` -- MiniGPT voice

Authentication and ownership are resolved server-side inside each session; the
client never supplies a student id and never receives the xAI key.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Query, WebSocket

from app.config import get_settings
from app.voice.conversation import (
    CLOSE_PROVIDER_UNAVAILABLE,
    ConversationVoiceSession,
)
from app.voice.lesson import LessonVoiceHub, LessonVoiceSession

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ws", tags=["voice"])

_hub: LessonVoiceHub | None = None


def get_hub() -> LessonVoiceHub:
    global _hub
    if _hub is None:
        _hub = LessonVoiceHub()
    return _hub


def configure_hub(board_service=None) -> LessonVoiceHub:
    """Wire the voice hub into the board service (publish sink)."""
    hub = get_hub()
    if board_service is not None:
        hub.bind_board(board_service)
    return hub


@router.websocket("/lessons/{lesson_id}")
async def lessons_ws(
    lesson_id: str,
    token: str | None = Query(default=None, description="JWT access token"),
    websocket: WebSocket = None,  # type: ignore[assignment]
) -> None:
    settings = get_settings()
    if not settings.grok_configured:
        logger.error("Grok Live Voice is not configured; refusing lesson socket")
        await websocket.close(code=CLOSE_PROVIDER_UNAVAILABLE, reason="live tutor is not configured")
        return
    hub = get_hub()
    session = LessonVoiceSession(
        websocket=websocket,
        lesson_id=lesson_id,
        hub=hub,
        settings=settings,
    )
    await session.run()


@router.websocket("/conversations/{conversation_id}/voice")
async def conversation_voice_ws(
    conversation_id: str,
    token: str | None = Query(default=None, description="JWT access token"),
    websocket: WebSocket = None,  # type: ignore[assignment]
) -> None:
    settings = get_settings()
    if not settings.grok_configured:
        logger.error("Grok Live Voice is not configured; refusing voice socket")
        await websocket.close(code=CLOSE_PROVIDER_UNAVAILABLE, reason="voice model is not configured")
        return
    hub = get_hub()
    session = ConversationVoiceSession(
        websocket=websocket,
        conversation_id=conversation_id,
        hub=hub,
        settings=settings,
    )
    await session.run()


__all__ = ["router", "configure_hub", "get_hub"]
