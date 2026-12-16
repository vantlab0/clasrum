"""Tutor speech generation: provider abstraction + Grok TTS adapter.

The teaching model only produces *text*.  A :class:`SpeechProvider` turns that
text into ordered PCM16 chunks; the realtime bridge forwards them to Flutter as
the existing ``audio.delta`` messages, so the working playback pipeline is
reused while the voice provider becomes replaceable.

Cancellation is first-class: an interruption marks the utterance cancelled and
the streaming generator stops yielding immediately.  Speech generation never
waits for board/drawing work.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import struct
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Protocol, runtime_checkable
from urllib.parse import urlencode

import httpx
import websockets

from app.config import Settings, get_settings
from app.teaching.errors import (
    SpeechCancelled,
    SpeechProviderError,
    SpeechProviderNotConfigured,
    SpeechStreamUnavailable,
)

logger = logging.getLogger(__name__)

#: 100 ms of 24 kHz mono PCM16 -> 4800 bytes.  Small enough for smooth playback
#: start, large enough to avoid per-frame WS overhead.
DEFAULT_CHUNK_BYTES = 4800


@dataclass(frozen=True)
class SpeechSynthesisRequest:
    text: str
    lesson_id: str
    segment_id: str
    utterance_id: str = field(default_factory=lambda: f"utt_{uuid.uuid4().hex}")
    language: str = "en"
    voice: str | None = None
    delivery_hints: dict[str, Any] = field(default_factory=dict)
    sample_rate: int = 24000
    audio_format: str = "pcm"


@dataclass(frozen=True)
class SpeechChunk:
    utterance_id: str
    segment_id: str
    sequence: int
    audio: bytes
    sample_rate: int
    audio_format: str = "pcm16"

    def to_audio_delta(self) -> dict[str, Any]:
        """Wire payload compatible with the existing Flutter audio pipeline."""
        return {
            "data": base64.b64encode(self.audio).decode("ascii"),
            "sample_rate": self.sample_rate,
            "sequence": self.sequence,
            "response_id": self.utterance_id,
            "segment_id": self.segment_id,
        }


@runtime_checkable
class SpeechProvider(Protocol):
    name: str

    def synthesize(self, request: SpeechSynthesisRequest) -> AsyncIterator[SpeechChunk]:
        ...


def _pcm_silence(seconds: float, sample_rate: int) -> bytes:
    samples = max(0, int(seconds * sample_rate))
    return b"\x00\x00" * samples


class GrokTtsProvider:
    """Grok TTS through the documented xAI ``POST /v1/tts`` REST endpoint.

    The API key never leaves the backend.  Output is requested as raw PCM16
    (``codec=pcm``) at the configured sample rate; the response is either raw
    ``audio/pcm`` bytes or a JSON envelope with base64 ``audio`` (both are
    handled).  Provider-side WebSocket streaming exists at ``/v1/tts`` but the
    REST call already yields audio progressively to our chunk consumer.
    """

    name = "grok_tts"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ws_connect: Callable[..., Any] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport
        self._ws_connect = ws_connect
        self.usage_chars = 0
        self.requests = 0
        self.failures = 0

    @property
    def configured(self) -> bool:
        return bool(self.settings.grok_tts_api_key.strip())

    def _endpoint(self) -> str:
        return self.settings.grok_tts_base_url.rstrip("/") + "/tts"

    def _ws_url(self, request: SpeechSynthesisRequest) -> str:
        base = self.settings.grok_tts_base_url.rstrip("/")
        if base.startswith("https://"):
            base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            base = "ws://" + base[len("http://") :]
        query = urlencode(
            {
                "voice": request.voice or self.settings.grok_tts_voice,
                "language": request.language or "en",
                "codec": "pcm",
                "sample_rate": int(self.settings.grok_tts_sample_rate),
            }
        )
        return f"{base}/tts?{query}"

    def _payload(self, request: SpeechSynthesisRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "text": request.text,
            "voice_id": request.voice or self.settings.grok_tts_voice,
            "language": request.language or "en",
            "output_format": {
                "codec": "pcm",
                "sample_rate": int(self.settings.grok_tts_sample_rate),
            },
            "text_normalization": True,
        }
        hints = request.delivery_hints or {}
        if isinstance(hints.get("speed"), (int, float)):
            payload["speed"] = min(1.5, max(0.7, float(hints["speed"])))
        return payload

    async def synthesize(self, request: SpeechSynthesisRequest) -> AsyncIterator[SpeechChunk]:
        if not self.configured:
            raise SpeechProviderNotConfigured(
                "Grok TTS is not configured (GROK_TTS_API_KEY)"
            )
        if not request.text.strip():
            return
        self.requests += 1
        self.usage_chars += len(request.text)
        if self.settings.grok_tts_streaming:
            produced = False
            stream = self._stream_ws(request)
            try:
                async for chunk in stream:
                    produced = True
                    yield chunk
                return
            except SpeechStreamUnavailable as exc:
                if produced:
                    # Never replay already-delivered audio through REST.
                    raise
                logger.warning(
                    "Grok TTS websocket unavailable; falling back to REST: %s", exc
                )
            finally:
                await stream.aclose()
        async for chunk in self._stream_rest(request):
            yield chunk

    async def _stream_ws(
        self, request: SpeechSynthesisRequest
    ) -> AsyncIterator[SpeechChunk]:
        """Provider-side streaming over the documented TTS WebSocket."""
        sample_rate = int(self.settings.grok_tts_sample_rate)
        connector = self._ws_connect or websockets.connect
        sequence = 0
        try:
            async with connector(
                self._ws_url(request),
                additional_headers={
                    "Authorization": f"Bearer {self.settings.grok_tts_api_key}"
                },
                open_timeout=float(self.settings.grok_tts_timeout_seconds),
            ) as ws:
                await ws.send(json.dumps({"type": "text.delta", "delta": request.text}))
                await ws.send(json.dumps({"type": "text.done"}))
                while True:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=float(self.settings.grok_tts_timeout_seconds)
                    )
                    if isinstance(raw, (bytes, bytearray)):
                        audio = bytes(raw)
                    else:
                        try:
                            data = json.loads(raw)
                        except (TypeError, ValueError) as exc:
                            raise SpeechProviderError(
                                f"Grok TTS sent an invalid frame: {exc}"
                            ) from None
                        kind = data.get("type")
                        if kind == "audio.done":
                            return
                        if kind == "error":
                            self.failures += 1
                            raise SpeechProviderError(
                                "Grok TTS stream error: "
                                + str(data.get("message") or data)[:300]
                            )
                        if kind != "audio.delta":
                            continue
                        try:
                            audio = base64.b64decode(str(data.get("delta") or ""))
                        except (TypeError, ValueError):
                            continue
                    if len(audio) % 2:
                        audio = audio[:-1]
                    if not audio:
                        continue
                    yield SpeechChunk(
                        utterance_id=request.utterance_id,
                        segment_id=request.segment_id,
                        sequence=sequence,
                        audio=audio,
                        sample_rate=sample_rate,
                    )
                    sequence += 1
        except asyncio.TimeoutError as exc:
            self.failures += 1
            raise SpeechStreamUnavailable("Grok TTS stream timed out") from exc
        except (OSError, websockets.WebSocketException) as exc:
            self.failures += 1
            raise SpeechStreamUnavailable(f"Grok TTS stream failed: {exc}") from exc

    async def _stream_rest(
        self, request: SpeechSynthesisRequest
    ) -> AsyncIterator[SpeechChunk]:
        sample_rate = int(self.settings.grok_tts_sample_rate)
        chunk_bytes = DEFAULT_CHUNK_BYTES
        sequence = 0
        pending = b""
        kwargs: dict[str, Any] = {}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            async with httpx.AsyncClient(
                timeout=float(self.settings.grok_tts_timeout_seconds), **kwargs
            ) as client:
                async with client.stream(
                    "POST",
                    self._endpoint(),
                    headers={
                        "Authorization": f"Bearer {self.settings.grok_tts_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=self._payload(request),
                ) as response:
                    if response.status_code >= 400:
                        body = (await response.aread())[:300]
                        self.failures += 1
                        raise SpeechProviderError(
                            f"Grok TTS returned HTTP {response.status_code}: "
                            f"{body.decode('utf-8', 'replace')}"
                        )
                    content_type = response.headers.get("content-type", "")
                    if "json" in content_type.lower():
                        # Documented envelope: {audio: base64, content_type,
                        # duration, audio_timestamps?}. Timestamps are kept out
                        # of the chunk stream for now.
                        payload = await response.aread()
                        try:
                            data = json.loads(payload)
                            audio = base64.b64decode(str(data.get("audio") or ""))
                        except (ValueError, TypeError) as exc:
                            self.failures += 1
                            raise SpeechProviderError(
                                f"Grok TTS returned an invalid JSON envelope: {exc}"
                            ) from None
                        for offset in range(0, len(audio), chunk_bytes):
                            yield SpeechChunk(
                                utterance_id=request.utterance_id,
                                segment_id=request.segment_id,
                                sequence=sequence,
                                audio=audio[offset : offset + chunk_bytes],
                                sample_rate=sample_rate,
                            )
                            sequence += 1
                        return
                    async for raw in response.aiter_bytes():
                        if not raw:
                            continue
                        pending += raw
                        while len(pending) >= chunk_bytes:
                            audio, pending = pending[:chunk_bytes], pending[chunk_bytes:]
                            yield SpeechChunk(
                                utterance_id=request.utterance_id,
                                segment_id=request.segment_id,
                                sequence=sequence,
                                audio=audio,
                                sample_rate=sample_rate,
                            )
                            sequence += 1
            if pending:
                # PCM16 frames are 2 bytes: never emit a dangling half sample.
                if len(pending) % 2:
                    pending += b"\x00"
                yield SpeechChunk(
                    utterance_id=request.utterance_id,
                    segment_id=request.segment_id,
                    sequence=sequence,
                    audio=pending,
                    sample_rate=sample_rate,
                )
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            self.failures += 1
            raise SpeechProviderError(f"Grok TTS request failed: {exc}") from exc


class MockSpeechProvider:
    """Deterministic tone generator for tests (no network)."""

    name = "mock_tts"

    def __init__(
        self,
        *,
        sample_rate: int = 24000,
        chunk_count: int = 2,
        fail: bool = False,
    ) -> None:
        self.sample_rate = sample_rate
        self.chunk_count = chunk_count
        self.fail = fail
        self.requests: list[SpeechSynthesisRequest] = []
        self.cancelled: list[str] = []

    def _tone(self, frequency: float, seconds: float) -> bytes:
        samples = int(self.sample_rate * seconds)
        return b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * frequency * i / self.sample_rate)))
            for i in range(samples)
        )

    async def synthesize(self, request: SpeechSynthesisRequest) -> AsyncIterator[SpeechChunk]:
        self.requests.append(request)
        if self.fail:
            raise SpeechProviderError("mock TTS failure")
        for sequence in range(self.chunk_count):
            if request.utterance_id in self.cancelled:
                raise SpeechCancelled(f"utterance {request.utterance_id} was cancelled")
            yield SpeechChunk(
                utterance_id=request.utterance_id,
                segment_id=request.segment_id,
                sequence=sequence,
                audio=self._tone(220.0 + sequence * 20, 0.05),
                sample_rate=self.sample_rate,
            )


class SpeechCoordinator:
    """Tracks utterances/chunk order and makes cancellation immediate.

    One coordinator per live session.  ``cancel`` marks the utterance so the
    streaming generator stops at the next chunk boundary; queued audio is the
    bridge's responsibility (it flushes on interruption).
    """

    def __init__(self, provider: SpeechProvider) -> None:
        self.provider = provider
        self._cancelled: set[str] = set()
        self._last_sequence: dict[str, int] = {}
        self._completed: set[str] = set()
        self._lock = asyncio.Lock()
        # Usage accounting (persisted to provider_usage_records).
        self.chunks_sent = 0
        self.audio_seconds = 0.0

    def is_cancelled(self, utterance_id: str) -> bool:
        return utterance_id in self._cancelled

    def cancel(self, utterance_id: str | None = None) -> str | None:
        """Cancel one utterance (or the most recent); returns its id."""
        target = utterance_id
        if target is None:
            target = next(reversed(self._last_sequence), None)
        if target is None:
            return None
        self._cancelled.add(target)
        return target

    def last_sequence(self, utterance_id: str) -> int:
        return int(self._last_sequence.get(utterance_id, -1))

    def completed(self, utterance_id: str) -> bool:
        return utterance_id in self._completed

    async def stream(
        self, request: SpeechSynthesisRequest
    ) -> AsyncIterator[SpeechChunk]:
        """Yield deduplicated, ordered chunks unless cancelled.

        The provider stream is explicitly closed in ``finally`` so a
        cancelled utterance tears down its HTTP/WebSocket connection
        immediately instead of waiting for garbage collection.
        """
        provider_stream = self.provider.synthesize(request)
        try:
            async for chunk in provider_stream:
                if chunk.utterance_id in self._cancelled:
                    raise SpeechCancelled(f"utterance {chunk.utterance_id} was cancelled")
                async with self._lock:
                    previous = self._last_sequence.get(chunk.utterance_id, -1)
                    if chunk.sequence <= previous:
                        # Duplicate provider chunk: never play it twice.
                        continue
                    self._last_sequence[chunk.utterance_id] = chunk.sequence
                self.chunks_sent += 1
                self.audio_seconds += len(chunk.audio) / 2 / max(1, chunk.sample_rate)
                yield chunk
        finally:
            close = getattr(provider_stream, "aclose", None)
            if close is not None:
                await close()
        if request.utterance_id not in self._cancelled:
            self._completed.add(request.utterance_id)

    def reset(self) -> None:
        self._cancelled.clear()
        self._last_sequence.clear()
        self._completed.clear()
        self.chunks_sent = 0
        self.audio_seconds = 0.0


def build_speech_provider(settings: Settings | None = None) -> SpeechProvider:
    resolved = settings or get_settings()
    if resolved.speech_provider == "mock":
        return MockSpeechProvider()
    return GrokTtsProvider(resolved)


__all__ = [
    "DEFAULT_CHUNK_BYTES",
    "GrokTtsProvider",
    "MockSpeechProvider",
    "SpeechChunk",
    "SpeechCoordinator",
    "SpeechProvider",
    "SpeechSynthesisRequest",
    "build_speech_provider",
    "_pcm_silence",
]
