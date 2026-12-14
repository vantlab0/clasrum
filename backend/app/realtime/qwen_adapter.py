"""Qwen Realtime transport over the real DashScope WebSocket.

Authority: ``docs/CONTRACTS.md`` §6 ("Qwen Realtime wire facts").

The adapter frames messages to DashScope's realtime API and consumes server
events. There is no offline/fake transport: lessons require a valid API key.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import websockets

from app.config import get_settings

logger = logging.getLogger(__name__)

REALTIME_URL = get_settings().qwen_realtime_url
MODEL = get_settings().qwen_model
VOICE = get_settings().qwen_voice
INPUT_RATE = get_settings().qwen_input_sample_rate
OUTPUT_RATE = get_settings().qwen_output_sample_rate

# Turn detection is configured by ``qwen_turn_detection`` (default
# ``semantic_vad_ec``): the provider detects speech end and commits the student
# turn itself. "manual" sends turn_detection as null (push-to-talk: the hub
# commits audio + creates the response explicitly) and remains the fallback.
# Microphone access itself is always gated in the hub (mic.unlock / barge-in),
# never by provider VAD alone.
MANUAL_TURN_DETECTION_VALUES = frozenset(
    {"", "off", "none", "null", "disabled", "manual", "push_to_talk", "push-to-talk"}
)
# Documented ``session.turn_detection.type`` values for Qwen3.8-Omni-Realtime
# (Alibaba Cloud Model Studio client-events reference, 2026-11-19):
# ``server_vad``, ``semantic_vad`` and ``semantic_vad_ec`` (Qwen3.8 series,
# most readily detects user speech to interrupt a model response). Other
# providers' types (e.g. LiveKit smart_turn) are NOT supported by Qwen and
# must fail closed to manual mode in build_turn_detection below.
VAD_TURN_DETECTION_VALUES = frozenset(
    {"semantic_vad", "semantic_vad_ec", "server_vad"}
)
# Documented ranges for the only tunable fields Alibaba publishes for
# turn_detection: threshold in [-1.0, 1.0] (default 0.5) and
# silence_duration_ms in [200, 6000] (default 800). ``prefix_padding_ms``,
# ``interrupt_response`` and ``create_response`` appear in server echoes as
# provider defaults but are not documented client inputs, so we never send
# them (inventing client parameters risks session.update rejections).
TURN_DETECTION_THRESHOLD_RANGE = (-1.0, 1.0)
SILENCE_DURATION_MS_RANGE = (200, 6000)
# Sentinel distinguishing "use configured turn detection" from an explicit
# ``None`` (manual) passed by a session rollover preserving negotiated VAD.
_UNSET_TURN_DETECTION = object()


def _clamp_silence_duration_ms(silence_ms: int) -> int:
    low, high = SILENCE_DURATION_MS_RANGE
    return max(low, min(high, int(silence_ms)))


def _clamp_threshold(threshold: float) -> float:
    low, high = TURN_DETECTION_THRESHOLD_RANGE
    return max(low, min(high, float(threshold)))


def build_turn_detection(
    configured: str, silence_ms: int, threshold: float | None = None
) -> dict[str, Any] | None:
    """Translate our turn-detection setting into the Qwen session payload.

    ``None`` is intentional: Qwen interprets a null ``turn_detection`` as
    manual/push-to-talk mode, where the hub controls every student turn.
    """
    value = str(configured or "").strip().lower()
    if value in MANUAL_TURN_DETECTION_VALUES:
        return None
    silence = _clamp_silence_duration_ms(silence_ms)
    if value.startswith("server_vad"):
        return {
            "type": "server_vad",
            "threshold": 0.5,
            "silence_duration_ms": silence,
        }
    if value == "semantic_vad":
        # Verified against Alibaba Cloud Model Studio Qwen-Omni-Realtime docs
        # (client events, updated 2026-11-19): semantic_vad is supported for
        # qwen3.8-omni-flash-realtime with threshold/silence_duration_ms.
        return {
            "type": "semantic_vad",
            "threshold": 0.1,
            "silence_duration_ms": silence,
        }
    if value == "semantic_vad_ec":
        # semantic_vad_ec (Qwen3.8 series): detects user speech to interrupt
        # the model response. Threshold history: the provider default (0.5)
        # missed quiet student speech ("no accepted speech" in production
        # logs); -0.8 then -0.3 over-triggered on small room noise and kept
        # interrupting the tutor. The threshold is configurable
        # (qwen_vad_threshold, default 0.2): more evidence required than
        # -0.3 while close-up speech (mic AGC on) is still detected.
        # silence_duration_ms is clamped to the documented
        # [200, 6000] range so a misconfigured env value can neither
        # endpoint on every natural pause nor stall turn-taking for seconds.
        return {
            "type": "semantic_vad_ec",
            "threshold": _clamp_threshold(
                0.2 if threshold is None else threshold
            ),
            "silence_duration_ms": silence,
        }
    # Unknown/unsupported values must fail closed: do not silently enable
    # provider VAD with a type Qwen does not document.
    return None


def echoed_turn_detection_type(echoed: Any) -> str | None:
    """Extract the negotiated turn-detection type from a session echo.

    ``session.updated`` echoes the complete negotiated ``turn_detection``
    object (or null when VAD is disabled). Returns the type string, or None
    when the echo carries no turn detection.
    """
    if isinstance(echoed, dict):
        value = echoed.get("type")
        return str(value) if value else None
    if isinstance(echoed, str) and echoed:
        return echoed
    return None


def validate_negotiated_turn_detection(
    requested: dict[str, Any] | None, echoed: Any
) -> str | None:
    """Verify Qwen accepted the requested turn detection in session.updated.

    Returns the negotiated type (None for manual). Raises ``ValueError`` when
    the echoed type differs from what we sent, so callers fail the handshake
    instead of assuming the configuration was accepted (e.g. the provider
    silently downgrading ``semantic_vad_ec`` on a model that lacks it).
    Threshold/silence drift is the caller's concern to log: the provider may
    legitimately clamp to its documented ranges.
    """
    requested_type = requested.get("type") if isinstance(requested, dict) else None
    negotiated_type = echoed_turn_detection_type(echoed)
    if requested_type != negotiated_type:
        raise ValueError(
            "Qwen negotiated turn_detection mismatch: "
            f"requested={requested_type!r} echoed={negotiated_type!r} ({echoed!r})"
        )
    return negotiated_type


# ---------------------------------------------------------------------------
# real DashScope transport
# ---------------------------------------------------------------------------


class QwenRealtimeSession:
    """Real Qwen Realtime session over DashScope WebSocket."""

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key
        self._ws: websockets.ClientConnection | None = None
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._reader_task: asyncio.Task[None] | None = None
        # Turn-detection type Qwen actually negotiated in session.updated
        # (None = manual/unknown until connect() validates the echo). The hub
        # reads this instead of trusting the configured value.
        self.negotiated_turn_detection: str | None = None
        self.negotiated_session_turn_detection: Any = None

    async def connect(
        self,
        instructions: str,
        tools: list[dict[str, Any]],
        *,
        turn_detection: Any = _UNSET_TURN_DETECTION,
    ) -> None:
        """Open a fresh Qwen session (empty server-side conversation).

        ``turn_detection`` defaults to the configured value. A rollover may
        pass the previously negotiated session turn-detection explicitly
        (including ``None`` for manual) to preserve the live VAD contract
        across the handoff instead of reverting to configuration.
        """
        settings = get_settings()
        url = f"{REALTIME_URL}?model={MODEL}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "X-DashScope-DataInspection": "disable",
        }
        handshake_timeout = max(1.0, float(getattr(settings, "qwen_handshake_timeout_seconds", 20.0)))
        try:
            self._ws = await asyncio.wait_for(
                websockets.connect(url, additional_headers=headers),
                timeout=handshake_timeout,
            )
        except Exception:
            await self.aclose()
            raise

        self._reader_task = asyncio.create_task(self._read_loop())

        # Turn detection: translate the configured value. Manual mode sends
        # null; a VAD value (server_vad / semantic_vad / ...) enables server
        # voice-activity detection + server turn detection.
        configured = str(getattr(settings, "qwen_turn_detection", "manual") or "manual")
        silence_ms = int(getattr(settings, "qwen_vad_silence_ms", 500) or 500)
        if turn_detection is _UNSET_TURN_DETECTION:
            turn_detection = build_turn_detection(
                configured,
                silence_ms,
                getattr(settings, "qwen_vad_threshold", None),
            )
        else:
            # Explicit rollover value: dict (VAD) or None (manual), preserved
            # verbatim and still validated against the session.updated echo.
            turn_detection = dict(turn_detection) if isinstance(turn_detection, dict) else None
            configured = str(turn_detection.get("type")) if isinstance(turn_detection, dict) else "manual"
        logger.warning(
            "turn detection configured (configured=%s, wire=%s)",
            configured, turn_detection,
        )
        try:
            await self._send(
                {
                    "type": "session.update",
                    "session": {
                        "instructions": instructions,
                        "modalities": ["audio", "text"],
                        "voice": VOICE,
                        "input_audio_format": "pcm",
                        "output_audio_format": "pcm",
                        "turn_detection": turn_detection,
                        "tools": tools,
                    },
                }
            )
            # Wait for session.updated (readiness) with a timeout.
            deadline = asyncio.get_event_loop().time() + handshake_timeout
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    raise TimeoutError("Qwen session.update readiness timed out")
                try:
                    event = await asyncio.wait_for(self._queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    raise TimeoutError("Qwen session.update readiness timed out")
                if event is None:
                    raise ConnectionError("Qwen WebSocket closed before session.updated")
                etype = event.get("type")
                if etype == "session.updated":
                    # Validate the actually-negotiated configuration instead
                    # of assuming our session.update was accepted: Qwen may
                    # silently downgrade/replace a type the connected model
                    # does not support (semantic_vad_ec is Qwen3.8-only).
                    echoed_session = event.get("session") if isinstance(event.get("session"), dict) else {}
                    echoed_td = echoed_session.get("turn_detection") if isinstance(echoed_session, dict) else None
                    try:
                        negotiated = validate_negotiated_turn_detection(
                            turn_detection, echoed_td
                        )
                    except ValueError as exc:
                        logger.error(
                            "turn detection NOT accepted as configured: %s "
                            "configured=%s wire=%s echoed=%s model=%s",
                            exc, configured, turn_detection, echoed_td, MODEL,
                        )
                        raise ConnectionError(str(exc)) from exc
                    self.negotiated_turn_detection = negotiated
                    self.negotiated_session_turn_detection = echoed_td
                    if isinstance(echoed_td, dict) and isinstance(turn_detection, dict):
                        if (
                            echoed_td.get("threshold") != turn_detection.get("threshold")
                            or echoed_td.get("silence_duration_ms")
                            != turn_detection.get("silence_duration_ms")
                        ):
                            logger.warning(
                                "turn detection tuning adjusted by Qwen "
                                "configured=%s wire=%s echoed=%s",
                                configured, turn_detection, echoed_td,
                            )
                    logger.warning(
                        "turn detection acknowledged by Qwen (session.updated); "
                        "configured=%s wire=%s echoed=%s negotiated=%s model=%s voice=%s",
                        configured,
                        turn_detection,
                        echoed_td,
                        negotiated,
                        MODEL,
                        VOICE,
                    )
                    return
                if etype == "error":
                    err = event.get("error") if isinstance(event.get("error"), dict) else {}
                    msg = err.get("message") or event.get("message") or "Qwen realtime error"
                    code = err.get("code") or event.get("code")
                    detail = f"{code}: {msg}" if code else str(msg)
                    raise ConnectionError(f"Qwen error during handshake: {detail}")
                # Ignore other events during handshake (e.g. session.created).
        except Exception:
            await self.aclose()
            raise

    async def append_audio(self, payload_b64: str) -> None:
        await self._send(
            {"type": "input_audio_buffer.append", "audio": payload_b64}
        )

    async def append_image(self, payload_b64: str) -> None:
        """Append a JPEG image (raw base64, no data: prefix) to the image buffer.

        Per Alibaba Qwen-Omni-Realtime docs: at least one
        input_audio_buffer.append must precede the first image, and the image
        buffer is committed together with the audio buffer via
        input_audio_buffer.commit. The hub owns that ordering/commit.
        """
        await self._send(
            {"type": "input_image_buffer.append", "image": payload_b64}
        )

    async def update_turn_detection(
        self, turn_detection: dict[str, Any] | None
    ) -> None:
        """Partial session.update for turn_detection only (null = manual)."""
        await self._send(
            {
                "type": "session.update",
                "session": {"turn_detection": turn_detection},
            }
        )

    async def update_instructions(self, instructions: str) -> None:
        """Replace session instructions via ``session.update``.

        Per Alibaba Qwen-Omni-Realtime docs, ``session.update`` replaces the
        instructions value but does NOT erase the server-side conversation
        history. Omni-Realtime documents no ``conversation.item.truncate`` /
        ``conversation.item.delete`` (those belong to the separate
        Qwen-Audio-Realtime API and must not be copied here). Discarding
        accumulated history therefore requires a fresh session (rollover),
        which the hub performs only at safe response boundaries.
        """
        await self._send(
            {
                "type": "session.update",
                "session": {"instructions": instructions},
            }
        )

    async def update_tools(self, tools: list[dict[str, Any]]) -> None:
        """Replace the exposed tool list via ``session.update``.

        Verified live against qwen3.8-omni-flash-realtime: adding and
        removing tools mid-session is accepted and reflected in subsequent
        response usage. Like instruction replacement, this does not erase
        conversation history. The hub only calls this at safe response
        boundaries (never mid-response), so no call can be stranded.
        """
        await self._send(
            {
                "type": "session.update",
                "session": {"tools": tools},
            }
        )

    async def commit_audio(self) -> None:
        await self._send({"type": "input_audio_buffer.commit"})

    async def clear_audio(self) -> None:
        """Discard an aborted answer before the student retries the question."""
        await self._send({"type": "input_audio_buffer.clear"})

    async def create_response(self) -> None:
        # Callers should prefer hub._request_response(): it serialises requests
        # and prevents overlapping/duplicate teaching responses.
        await self._send({"type": "response.create"})

    async def cancel_response(self) -> None:
        await self._send({"type": "response.cancel"})

    async def function_call_output(
        self, call_id: str, output: str, *, continue_response: bool = False
    ) -> None:
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                },
            }
        )
        # By default the hub requests the continuation via its guarded
        # _request_response() after the tool result has been persisted and the
        # client's audio gate has been released. Flow-control tools such as
        # wait_for_student and failed tools never pass continue_response=True.
        if continue_response:
            await self.create_response()

    async def prompt_text(self, text: str) -> None:
        """Add a system/user instruction; response.create is hub-owned."""
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )

    async def iterate(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
        if self._ws is not None:
            await self._ws.close()

    # -- internals -------------------------------------------------------

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("Qwen session not connected")
        # Verbose, structured: log EVERY message sent to the realtime model.
        # Raw audio bytes are replaced with their length; all other fields
        # (incl. conversation items, tool outputs, instructions) are logged.
        logger.info("qwen.send type=%s %s", payload.get("type"), _scrub_for_log(payload))
        await self._ws.send(json.dumps(payload))

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for message in self._ws:
                event = json.loads(message)
                # Verbose, structured: log EVERY event received from the model.
                # Raw audio `delta` for audio frames is replaced with its length;
                # argument/transcript `delta` fields are kept intact.
                etype = event.get("type") if isinstance(event, dict) else None
                if etype in {"response.audio.delta", "response.output_audio.delta"} and isinstance(event, dict):
                    safe_event = {**event, "delta": _audio_len(event.get("delta"))}
                else:
                    safe_event = event
                logger.info(
                    "qwen.recv type=%s %s",
                    etype if isinstance(event, dict) else type(event).__name__,
                    _scrub_for_log(safe_event),
                )
                await self._queue.put(event)
        except Exception as exc:  # pragma: no cover - transport errors
            logger.warning("Qwen read loop ended: %s", exc)
        finally:
            logger.info("qwen.recv stream_ended (read loop finished)")
            await self._queue.put(None)




def _audio_len(value: Any) -> str:
    return f"<audio b64 len={len(value) if isinstance(value, str) else 0}>"


def _scrub_for_log(value: Any, _depth: int = 0) -> Any:
    """Return a JSON-safe copy with raw audio base64 replaced by length.

    Everything else (action details, conversation items, tool arguments,
    tool outputs, transcripts, board payloads, ids, statuses) is preserved.
    """
    if _depth > 12:
        return "<max-depth>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in value.items():
            if key in _AUDIO_BLOB_KEYS and isinstance(val, str):
                out[key] = f"<audio b64 len={len(val)}>"
            else:
                out[key] = _scrub_for_log(val, _depth + 1)
        return out
    if isinstance(value, list):
        return [_scrub_for_log(item, _depth + 1) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


# Keys whose values are raw base64 audio blobs (never logged verbatim).
_AUDIO_BLOB_KEYS = frozenset({"audio", "audio_delta", "pcm", "audio_b64", "payload_b64"})


__all__ = [
    "QwenRealtimeSession",
    "build_turn_detection",
    "echoed_turn_detection_type",
    "validate_negotiated_turn_detection",
]
