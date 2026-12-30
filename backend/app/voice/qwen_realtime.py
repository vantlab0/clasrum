"""Qwen-Audio-3.1-Realtime speech-to-speech adapter.

Backend-managed WebSocket client for Alibaba Model Studio realtime API.
The API key is held only on the server; Flutter never sees it.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

import websockets

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

Connector = Callable[..., Awaitable[Any]]


@dataclass
class QwenRealtimeSessionConfig:
    """Everything needed to open one Qwen realtime session."""

    instructions: str
    tools: list[dict[str, Any]] = field(default_factory=list)
    voice: str = "David_v3.1"
    model: str = "qwen-audio-3.1-realtime-flash"
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    turn_detection: str = "smart_turn_v2"  # smart_turn_v2|smart_turn|server_vad|none
    vad_silence_ms: int = 700
    vad_threshold: float = 0.35
    vad_prefix_padding_ms: int = 300
    kickoff_text: str | None = None


class QwenRealtimeSession:
    """One backend Qwen realtime connection with a small, testable surface."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        config: QwenRealtimeSessionConfig,
        connector: Connector | None = None,
        url: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.config = config
        self._connector = connector or websockets.connect
        self._url = (url or self.settings.effective_qwen_realtime_base_url).strip()
        self._ws: Any = None
        self._pending: list[dict[str, Any]] = []
        self._closed = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self.conversation_id: str | None = None
        self.session_id: str | None = None
        self.provider_turn_detection: dict[str, Any] | None = None
        self.connected_at: float = 0.0
        self.last_event_at: float = 0.0
        self.reconnect_attempts = 0
        self._started = False

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._closed.is_set()

    def _endpoint(self) -> str:
        base = self._url
        if not base:
            return base
        separator = "&" if "?" in base else "?"
        # Allow base URL to already include model.
        if "model=" in base:
            return base
        return f"{base}{separator}model={self.config.model}"

    async def connect(self) -> None:
        if not self.settings.effective_qwen_realtime_api_key:
            raise QwenRealtimeNotConfigured(
                "Qwen realtime is not configured (QWEN_REALTIME_API_KEY/QWEN_API_KEY)"
            )
        if not self._url:
            raise QwenRealtimeNotConfigured(
                "Qwen realtime is not configured (QWEN_REALTIME_BASE_URL/QWEN_REALTIME_URL)"
            )
        timeout = max(1.0, float(self.settings.qwen_realtime_connect_timeout_seconds))
        headers = {
            "Authorization": f"Bearer {self.settings.effective_qwen_realtime_api_key}",
            "X-DashScope-DataInspection": "disable",
        }
        self._ws = await asyncio.wait_for(
            self._connector(self._endpoint(), additional_headers=headers),
            timeout=timeout,
        )
        self._closed = asyncio.Event()
        self.connected_at = time.monotonic()
        await self.update_session()
        updated = await self._wait_for(
            {"session.updated", "session.created"},
            max(1.0, float(self.settings.qwen_realtime_handshake_timeout_seconds)),
        )
        self._capture_session(updated)
        # If we got session.created first, wait briefly for session.updated.
        if str(updated.get("type") or "") == "session.created":
            try:
                updated2 = await self._wait_for(
                    {"session.updated"},
                    max(1.0, float(self.settings.qwen_realtime_handshake_timeout_seconds)),
                )
                self._capture_session(updated2)
            except QwenRealtimeHandshakeError:
                logger.info("qwen realtime: no session.updated after session.created; continuing")
        if self.config.kickoff_text and not self._started:
            self._started = True
            await self.send_text(self.config.kickoff_text)
            await self.request_response()

    def _capture_session(self, event: dict[str, Any]) -> None:
        session = event.get("session")
        if isinstance(session, dict):
            if session.get("id"):
                self.session_id = str(session["id"])
            td = session.get("turn_detection")
            if isinstance(td, dict):
                self.provider_turn_detection = dict(td)
            elif td is None and "turn_detection" in session:
                self.provider_turn_detection = None
        conv = event.get("conversation")
        if isinstance(conv, dict) and conv.get("id"):
            self.conversation_id = str(conv["id"])

    async def _wait_for(self, types: set[str], timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise QwenRealtimeHandshakeError(
                    f"timed out waiting for {sorted(types)} from Qwen realtime"
                )
            try:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                raise QwenRealtimeHandshakeError(
                    f"timed out waiting for {sorted(types)} from Qwen realtime"
                ) from None
            event = _decode(raw)
            if event is None:
                continue
            etype = str(event.get("type") or "")
            if etype == "error":
                raise QwenRealtimeProtocolError(_error_message(event))
            if etype in types:
                return event
            # Buffer non-handshake events so iterate() can deliver them in order.
            self._pending.append(event)

    async def send(self, event: dict[str, Any]) -> None:
        if self._ws is None:
            raise QwenRealtimeConnectionError("Qwen realtime socket is not connected")
        async with self._send_lock:
            await self._ws.send(json.dumps(event))

    def _turn_detection_payload(self) -> dict[str, Any] | None:
        mode = str(self.config.turn_detection or "").strip().lower()
        if not mode or mode in {"none", "null", "off", "manual"}:
            return None
        if mode == "server_vad":
            return {
                "type": "server_vad",
                "threshold": float(self.config.vad_threshold),
                "prefix_padding_ms": int(self.config.vad_prefix_padding_ms),
                "silence_duration_ms": int(self.config.vad_silence_ms),
            }
        # smart_turn_v2 / smart_turn (recommended for Qwen Audio 3.1 realtime)
        return {"type": mode}

    def session_payload(self) -> dict[str, Any]:
        # Flat shape matches Qwen realtime examples (also used by our smoke test).
        session: dict[str, Any] = {
            "instructions": self.config.instructions,
            "modalities": ["audio", "text"],
            "voice": self.config.voice,
            "input_audio_format": "pcm",
            "output_audio_format": "pcm",
            "turn_detection": self._turn_detection_payload(),
            "tools": list(self.config.tools),
        }
        # Some Qwen realtime deployments accept nested audio config; include it
        # non-conflictingly for sample-rate clarity.
        session["audio"] = {
            "input": {"format": {"type": "audio/pcm", "rate": int(self.config.input_sample_rate)}},
            "output": {"format": {"type": "audio/pcm", "rate": int(self.config.output_sample_rate)}},
        }
        if self.config.tools:
            session["tool_choice"] = "auto"
        return session

    async def update_session(self, *, instructions: str | None = None) -> None:
        if instructions is not None:
            self.config.instructions = instructions
        await self.send({"type": "session.update", "session": self.session_payload()})

    async def append_audio(self, pcm16: bytes | str) -> None:
        audio = (
            pcm16
            if isinstance(pcm16, str)
            else base64.b64encode(bytes(pcm16)).decode("ascii")
        )
        if not audio:
            return
        await self.send({"type": "input_audio_buffer.append", "audio": audio})

    async def commit_audio(self) -> None:
        await self.send({"type": "input_audio_buffer.commit"})

    async def clear_audio(self) -> None:
        await self.send({"type": "input_audio_buffer.clear"})

    async def send_text(self, text: str, *, role: str = "user") -> None:
        await self.send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": role,
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )

    async def request_response(self) -> None:
        await self.send({"type": "response.create"})

    async def cancel_response(self) -> None:
        try:
            await self.send({"type": "response.cancel"})
        except Exception:  # pragma: no cover - cancel is best effort
            logger.debug("Qwen realtime response.cancel failed", exc_info=True)

    async def send_tool_output(
        self,
        call_id: str,
        output: str,
        *,
        request_continuation: bool = True,
    ) -> None:
        await self.send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                },
            }
        )
        if request_continuation:
            await self.request_response()

    async def iterate(self) -> AsyncIterator[dict[str, Any]]:
        while self._pending:
            yield self._pending.pop(0)
        while self._ws is not None and not self._closed.is_set():
            try:
                raw = await self._ws.recv()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._closed.is_set():
                    return
                raise QwenRealtimeConnectionError(str(exc)) from exc
            event = _decode(raw)
            if event is None:
                continue
            self.last_event_at = time.monotonic()
            etype = str(event.get("type") or "")
            if etype == "conversation.created":
                conversation = event.get("conversation")
                if isinstance(conversation, dict) and conversation.get("id"):
                    self.conversation_id = str(conversation["id"])
            yield event

    async def reconnect(self) -> None:
        self.reconnect_attempts += 1
        try:
            await self.close()
        except Exception:  # pragma: no cover - best effort
            pass
        await self.connect()

    async def close(self) -> None:
        self._closed.set()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # pragma: no cover - best effort
                logger.debug("Qwen realtime socket close failed", exc_info=True)

    @staticmethod
    def event_type(event: dict[str, Any]) -> str:
        return str(event.get("type") or "")

    @staticmethod
    def usage_from_event(event: dict[str, Any]) -> dict[str, Any] | None:
        response = event.get("response")
        usage = response.get("usage") if isinstance(response, dict) else None
        if not isinstance(usage, dict):
            usage = event.get("usage")
        return usage if isinstance(usage, dict) else None


def pcm16_samples_from_b64(data: str) -> list[int]:
    raw = base64.b64decode(data)
    # 16-bit little-endian signed PCM
    return [int.from_bytes(raw[i : i + 2], "little", signed=True) for i in range(0, len(raw) - 1, 2)]


def _decode(raw: Any) -> dict[str, Any] | None:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        event = json.loads(raw)
    except Exception:
        logger.debug("Qwen realtime non-JSON frame ignored")
        return None
    return event if isinstance(event, dict) else None


def _error_message(event: dict[str, Any]) -> str:
    err = event.get("error")
    if isinstance(err, dict):
        message = str(err.get("message") or err.get("code") or err)
        code = err.get("code")
        if code:
            return f"{code}: {message}"
        return message
    if err:
        return str(err)
    return json.dumps(event)[:500]


class QwenRealtimeError(RuntimeError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class QwenRealtimeNotConfigured(QwenRealtimeError):
    pass


class QwenRealtimeConnectionError(QwenRealtimeError):
    pass


class QwenRealtimeHandshakeError(QwenRealtimeError):
    pass


class QwenRealtimeProtocolError(QwenRealtimeError):
    pass


AUDIO_TRANSCRIPT_DONE = frozenset({
    "response.audio_transcript.done",
    "response.output_audio_transcript.done",
})
AUDIO_TRANSCRIPT_DELTA = frozenset({
    "response.audio_transcript.delta",
    "response.output_audio_transcript.delta",
})
AUDIO_ONLY_DELTA = frozenset({
    "response.audio.delta",
    "response.output_audio.delta",
})
STUDENT_TRANSCRIPT_EVENTS = frozenset({
    "conversation.item.input_audio_transcription.completed",
    "conversation.item.input_audio_transcription.delta",
    "conversation.item.input_audio_transcription.updated",
})
FUNCTION_CALL_DONE = frozenset({"response.function_call_arguments.done"})
FUNCTION_CALL_DELTA = frozenset({"response.function_call_arguments.delta"})

__all__ = [
    "AUDIO_ONLY_DELTA",
    "AUDIO_TRANSCRIPT_DELTA",
    "AUDIO_TRANSCRIPT_DONE",
    "FUNCTION_CALL_DELTA",
    "FUNCTION_CALL_DONE",
    "QwenRealtimeError",
    "QwenRealtimeNotConfigured",
    "QwenRealtimeConnectionError",
    "QwenRealtimeHandshakeError",
    "QwenRealtimeProtocolError",
    "QwenRealtimeSession",
    "QwenRealtimeSessionConfig",
    "STUDENT_TRANSCRIPT_EVENTS",
    "pcm16_samples_from_b64",
]
