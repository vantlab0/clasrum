"""xAI Grok Live Voice realtime adapter (speech-to-speech WebSocket).

Backend-managed client for the official Grok Voice Agent API::

    wss://api.x.ai/v1/realtime?model=grok-voice-latest
    Authorization: Bearer <XAI_API_KEY>

The protocol is the OpenAI-Realtime-style event set documented by xAI:
``session.update`` configures instructions/voice/audio formats/server VAD/tools;
``input_audio_buffer.append`` streams base64 PCM16 microphone audio;
``conversation.item.create`` delivers function-call outputs; ``response.create``
asks for the next assistant turn. Server events include audio and transcript
deltas, speech start/stop, function-call arguments and ``response.done``.

The API key is held only here, on the server. Flutter never sees it.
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

#: Server event aliases across Grok/OpenAI-compatible revisions.
AUDIO_DELTA_EVENTS = frozenset(
    {
        "response.audio.delta",
        "response.output_audio.delta",
        "response.audio_transcript.delta",
        "response.output_audio_transcript.delta",
    }
)
AUDIO_TRANSCRIPT_DELTA = frozenset(
    {
        "response.audio_transcript.delta",
        "response.output_audio_transcript.delta",
    }
)
AUDIO_TRANSCRIPT_DONE = frozenset(
    {
        "response.audio_transcript.done",
        "response.output_audio_transcript.done",
    }
)
AUDIO_ONLY_DELTA = frozenset(
    {
        "response.audio.delta",
        "response.output_audio.delta",
    }
)
STUDENT_TRANSCRIPT_EVENTS = frozenset(
    {
        "conversation.item.input_audio_transcription.completed",
        "conversation.item.input_audio_transcription.delta",
        "conversation.item.input_audio_transcription.updated",
    }
)
FUNCTION_CALL_DONE = frozenset(
    {
        "response.function_call_arguments.done",
    }
)
FUNCTION_CALL_DELTA = frozenset(
    {
        "response.function_call_arguments.delta",
    }
)

Connector = Callable[..., Awaitable[Any]]


@dataclass
class GrokSessionConfig:
    """Everything needed to open one Grok realtime session."""

    instructions: str
    tools: list[dict[str, Any]] = field(default_factory=list)
    voice: str = "eve"
    model: str = "grok-voice-latest"
    reasoning_effort: str = "high"
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    vad_silence_ms: int = 800
    vad_threshold: float = 0.5
    #: Audio (ms) kept before detected speech so short onsets ("hmm", a quick
    #: interruption) are not clipped. Official ``RealtimeTurnDetection`` field.
    vad_prefix_padding_ms: int = 300
    #: xAI Grok Live supports exactly one automatic turn-detection mode,
    #: ``server_vad`` (or ``null`` for manual). There is no ``semantic_vad``
    #: type, ``eagerness`` or ``interrupt_response`` field in the official
    #: schema — those are OpenAI Realtime concepts and must not be sent.
    server_vad: bool = True
    resumption: bool = True
    #: Optional seeded user turn to make the tutor start teaching.
    kickoff_text: str | None = None


class GrokSession:
    """One backend Grok realtime connection with a small, testable surface."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        config: GrokSessionConfig,
        connector: Connector | None = None,
        url: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.config = config
        self._connector = connector or websockets.connect
        self._url = url or self.settings.grok_live_base_url
        self._ws: Any = None
        self._pending: list[dict[str, Any]] = []
        self._closed = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self.conversation_id: str | None = None
        self.session_id: str | None = None
        #: Turn detection actually negotiated with the provider, captured
        #: from the ``session.updated``/``session.created`` echo. ``None``
        #: until the handshake confirms it; callers must not treat the
        #: requested config as proof of the negotiated mode.
        self.provider_turn_detection: dict[str, Any] | None = None
        self.connected_at: float = 0.0
        self.last_event_at: float = 0.0
        self.reconnect_attempts = 0
        self._started = False

    # -- lifecycle ---------------------------------------------------------
    @property
    def is_connected(self) -> bool:
        return self._ws is not None and not self._closed.is_set()

    def _endpoint(self) -> str:
        params: list[str] = []
        if self.config.model:
            params.append(f"model={self.config.model}")
        if self.config.resumption and self.conversation_id:
            params.append(f"conversation_id={self.conversation_id}")
        if not params:
            return self._url
        separator = "&" if "?" in self._url else "?"
        return self._url + separator + "&".join(params)

    async def connect(self) -> None:
        """Open the socket and wait for the configured session handshake."""
        if not self.settings.grok_live_api_key.strip():
            raise GrokNotConfigured(
                "Grok Live Voice is not configured (GROK_LIVE_API_KEY)"
            )
        timeout = max(1.0, float(self.settings.grok_live_connect_timeout_seconds))
        headers = {"Authorization": f"Bearer {self.settings.grok_live_api_key}"}
        self._ws = await asyncio.wait_for(
            self._connector(self._endpoint(), additional_headers=headers),
            timeout=timeout,
        )
        self._closed = asyncio.Event()
        self.connected_at = time.monotonic()
        # Apply our configuration immediately; session.created may arrive
        # before or after it, and is consumed by the handshake loop if so.
        await self.update_session()
        updated = await self._wait_for(
            {"session.updated"},
            max(1.0, float(self.settings.grok_live_handshake_timeout_seconds)),
        )
        self._verify_negotiated_turn_detection(updated)
        if self.config.kickoff_text and not self._started:
            # Seed the first turn only once: a reconnect must not re-greet or
            # re-teach from the beginning.
            self._started = True
            await self.send_text(self.config.kickoff_text)
            await self.request_response()

    async def _wait_for(self, types: set[str], timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GrokHandshakeError(
                    f"timed out waiting for {sorted(types)} from Grok"
                )
            try:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                raise GrokHandshakeError(
                    f"timed out waiting for {sorted(types)} from Grok"
                ) from None
            event = _decode(raw)
            if event is None:
                continue
            etype = str(event.get("type") or "")
            if etype == "error":
                raise GrokProtocolError(_error_message(event))
            if etype == "session.created":
                session = event.get("session")
                if isinstance(session, dict):
                    self.session_id = str(session.get("id") or "") or None
                    self._capture_turn_detection(session)
                continue
            if etype in types:
                return event
            # Buffer anything else (audio can arrive before session.updated on
            # some servers) so iterate() can still deliver it in order.
            self._pending.append(event)

    # -- sending -----------------------------------------------------------
    async def send(self, event: dict[str, Any]) -> None:
        if self._ws is None:
            raise GrokConnectionError("Grok socket is not connected")
        async with self._send_lock:
            await self._ws.send(json.dumps(event))

    def session_payload(self) -> dict[str, Any]:
        session: dict[str, Any] = {
            "model": self.config.model,
            "instructions": self.config.instructions,
            "voice": self.config.voice,
            "reasoning": {"effort": self.config.reasoning_effort},
            "audio": {
                "input": {
                    "format": {
                        "type": "audio/pcm",
                        "rate": int(self.config.input_sample_rate),
                    }
                },
                "output": {
                    "format": {
                        "type": "audio/pcm",
                        "rate": int(self.config.output_sample_rate),
                    }
                },
            },
            "tools": list(self.config.tools),
            "tool_choice": "auto",
        }
        if self.config.server_vad:
            session["turn_detection"] = {
                "type": "server_vad",
                "threshold": float(self.config.vad_threshold),
                "prefix_padding_ms": int(self.config.vad_prefix_padding_ms),
                "silence_duration_ms": int(self.config.vad_silence_ms),
            }
        else:
            session["turn_detection"] = None
        return session

    def _capture_turn_detection(self, session: dict[str, Any]) -> None:
        """Record the provider-echoed turn detection, if it echoes one.

        The official session object carries it at the top level; tolerate
        the nested ``audio.input.turn_detection`` shape as well.
        """
        candidate = session.get("turn_detection")
        if not isinstance(candidate, dict):
            audio = session.get("audio")
            inp = audio.get("input") if isinstance(audio, dict) else None
            nested = inp.get("turn_detection") if isinstance(inp, dict) else None
            candidate = nested if isinstance(nested, dict) else None
        if candidate is not None:
            self.provider_turn_detection = dict(candidate)

    def _verify_negotiated_turn_detection(self, session_updated: dict[str, Any]) -> None:
        """Fail the handshake if the provider negotiated a different mode.

        Only an explicit echo can contradict us: when the provider echoes
        ``turn_detection`` we require the exact mode we configured, so the
        lesson layer never advertises provider VAD that Grok did not apply.
        """
        session = session_updated.get("session")
        if isinstance(session, dict):
            self._capture_turn_detection(session)
        negotiated = self.provider_turn_detection
        if negotiated is None:
            logger.info(
                "grok session.updated carried no turn_detection echo; "
                "requested server_vad=%s assumed applied",
                self.config.server_vad,
            )
            return
        expected_type = "server_vad" if self.config.server_vad else None
        actual_type = negotiated.get("type")
        if actual_type != expected_type:
            raise GrokProtocolError(
                "Grok negotiated turn_detection=%r, expected %r"
                % (actual_type, expected_type)
            )
        logger.info("grok negotiated turn_detection=%s", negotiated)

    async def update_session(self, *, instructions: str | None = None) -> None:
        if instructions is not None:
            self.config.instructions = instructions
        await self.send({"type": "session.update", "session": self.session_payload()})

    async def append_audio(self, pcm16: bytes | str) -> None:
        """Append microphone audio (raw PCM16 bytes or already-base64 text)."""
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
            logger.debug("Grok response.cancel failed", exc_info=True)

    async def send_tool_output(
        self,
        call_id: str,
        output: str,
        *,
        request_continuation: bool = True,
    ) -> None:
        """Deliver one function-call result and let Grok continue."""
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

    # -- receiving ---------------------------------------------------------
    async def iterate(self) -> AsyncIterator[dict[str, Any]]:
        """Yield every server event in order until the socket closes."""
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
                raise GrokConnectionError(str(exc)) from exc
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
        """Reconnect the provider socket, preserving the conversation if possible."""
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
                logger.debug("Grok socket close failed", exc_info=True)

    # -- event helpers -----------------------------------------------------
    @staticmethod
    def event_type(event: dict[str, Any]) -> str:
        return str(event.get("type") or "")

    @staticmethod
    def audio_delta(event: dict[str, Any]) -> str | None:
        if GrokSession.event_type(event) not in AUDIO_ONLY_DELTA:
            return None
        delta = event.get("delta")
        return delta if isinstance(delta, str) and delta else None

    @staticmethod
    def transcript_delta(event: dict[str, Any]) -> str | None:
        if GrokSession.event_type(event) not in AUDIO_TRANSCRIPT_DELTA:
            return None
        delta = event.get("delta")
        return delta if isinstance(delta, str) and delta else None

    @staticmethod
    def student_transcript(event: dict[str, Any]) -> str | None:
        etype = GrokSession.event_type(event)
        if etype not in STUDENT_TRANSCRIPT_EVENTS:
            return None
        value = event.get("transcript") or event.get("text") or event.get("delta")
        return str(value).strip() if value else None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class GrokError(Exception):
    code = "grok_error"
    retryable = True

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class GrokNotConfigured(GrokError):
    code = "grok_not_configured"
    retryable = False


class GrokConnectionError(GrokError):
    code = "grok_unavailable"


class GrokHandshakeError(GrokError):
    code = "grok_handshake_failed"


class GrokProtocolError(GrokError):
    code = "grok_protocol_error"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _decode(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _error_message(event: dict[str, Any]) -> str:
    error = event.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "Grok error")
    return str(error or "Grok error")


def pcm16_samples_from_b64(value: str) -> int:
    """Number of PCM16 mono samples in a base64 chunk (for usage accounting)."""
    try:
        return len(base64.b64decode(value)) // 2
    except Exception:
        return 0


__all__ = [
    "AUDIO_DELTA_EVENTS",
    "AUDIO_ONLY_DELTA",
    "AUDIO_TRANSCRIPT_DELTA",
    "AUDIO_TRANSCRIPT_DONE",
    "FUNCTION_CALL_DELTA",
    "FUNCTION_CALL_DONE",
    "GrokConnectionError",
    "GrokError",
    "GrokHandshakeError",
    "GrokNotConfigured",
    "GrokProtocolError",
    "GrokSession",
    "GrokSessionConfig",
    "STUDENT_TRANSCRIPT_EVENTS",
    "pcm16_samples_from_b64",
]
