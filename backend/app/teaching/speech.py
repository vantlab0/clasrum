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
    #: Optional provider timestamp metadata for the characters covered by this
    #: chunk. ``graph_chars[i]`` is spoken during ``graph_times[i]`` (seconds
    #: from the start of the utterance). Only real provider data is ever set.
    graph_chars: tuple[str, ...] = ()
    graph_times: tuple[tuple[float, float], ...] = ()
    audio_duration: float | None = None

    def to_audio_delta(self) -> dict[str, Any]:
        """Wire payload compatible with the existing Flutter audio pipeline."""
        return {
            "data": base64.b64encode(self.audio).decode("ascii"),
            "sample_rate": self.sample_rate,
            "sequence": self.sequence,
            "response_id": self.utterance_id,
            "segment_id": self.segment_id,
        }


class SpeechTimeline:
    """Character-level provider timing for one utterance.

    Merge is defensive: the provider may repeat a prefix, send the whole
    document at once, or send malformed lengths. Bad data is discarded and
    counted -- it is never interpolated and presented as provider timing.
    """

    def __init__(self, text: str) -> None:
        self.text = text or ""
        self.chars: list[str] = []
        self.times: list[tuple[float, float]] = []
        self.duration: float = 0.0
        self.malformed: int = 0
        self.updates: int = 0

    @property
    def complete(self) -> bool:
        return bool(self.chars) and len(self.chars) >= len(self.text)

    def _valid(self, chars: list[str], times: list[tuple[float, float]]) -> bool:
        if len(chars) != len(times) or not chars:
            return False
        previous_end = -1.0
        for start, end in times:
            if start < 0 or end < start or start + 1e-6 < previous_end:
                return False
            previous_end = end
        return True

    def note_duration(self, duration: float | None) -> None:
        if duration is not None and duration > 0:
            self.duration = max(self.duration, float(duration))

    def merge(
        self,
        chars: list[str] | tuple[str, ...],
        times: list[tuple[float, float]] | tuple[tuple[float, float], ...],
        *,
        duration: float | None = None,
    ) -> bool:
        chars_list = [str(char) for char in chars]
        times_list = [(float(start), float(end)) for start, end in times]
        self.note_duration(duration)
        if not self._valid(chars_list, times_list):
            self.malformed += 1
            return False
        incoming = "".join(chars_list)
        if not incoming:
            self.malformed += 1
            return False
        if not self.chars:
            target = 0
        else:
            existing = "".join(self.chars)
            if self.text.startswith(incoming, len(existing)):
                # Normal provider behaviour: the next timing frame continues
                # exactly where the previous one stopped.
                target = len(existing)
            elif incoming.startswith(existing):
                target = 0
            elif existing.startswith(incoming):
                target = 0
            else:
                target = self.text.find(incoming)
                if target < 0:
                    # Try the longest common prefix to salvage a partial update.
                    common = 0
                    for a, b in zip(existing, incoming):
                        if a != b:
                            break
                        common += 1
                    if common < 4:
                        self.malformed += 1
                        return False
                    target = 0
                    chars_list = chars_list[:common]
                    times_list = times_list[:common]
        merged_chars = list(self.chars)
        merged_times = list(self.times)
        for offset, (char, timing) in enumerate(zip(chars_list, times_list)):
            index = target + offset
            while len(merged_chars) <= index:
                merged_chars.append("")
                merged_times.append((0.0, 0.0))
            merged_chars[index] = char
            merged_times[index] = timing
        self.chars = merged_chars
        self.times = merged_times
        self.updates += 1
        if duration is not None and duration > 0:
            self.duration = max(self.duration, max(end for _, end in self.times))
        return True

    def time_for_char(self, index: int) -> tuple[float, float] | None:
        if index < 0 or index >= len(self.times):
            return None
        start, end = self.times[index]
        if end <= 0 and start <= 0:
            return None
        return start, end

    def time_for_span(self, start: int, end: int) -> tuple[float, float] | None:
        if start < 0 or end <= start or start >= len(self.times):
            return None
        covered = self.times[start:min(end, len(self.times))]
        if not covered:
            return None
        return covered[0][0], max(item[1] for item in covered)


def parse_graph_times(raw: Any) -> list[tuple[float, float]]:
    """Accept ``[{start,end}]`` or ``[[start,end]]`` (the live API uses lists)."""
    parsed: list[tuple[float, float]] = []
    if not isinstance(raw, list):
        return parsed
    for item in raw:
        try:
            if isinstance(item, dict):
                parsed.append((float(item["start"]), float(item["end"])))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                parsed.append((float(item[0]), float(item[1])))
        except (KeyError, TypeError, ValueError):
            return []
    return parsed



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
                "with_timestamps": "true",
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
            # Real per-character provider timings for board reveal alignment.
            "with_timestamps": True,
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
        # PCM16 is a byte stream: a provider frame may end mid-sample. Carry
        # the dangling byte into the next frame instead of trimming it (which
        # byte-swaps every later sample of that frame into harsh noise).
        pending = b""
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
                    graph_chars: tuple[str, ...] = ()
                    graph_times: tuple[tuple[float, float], ...] = ()
                    duration: Any = None
                    if isinstance(raw, (bytes, bytearray)):
                        audio = pending + bytes(raw)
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
                            audio = pending + base64.b64decode(str(data.get("delta") or ""))
                        except (TypeError, ValueError):
                            continue
                        timestamps = data.get("audio_timestamps")
                        if isinstance(timestamps, dict):
                            graph_chars = tuple(
                                str(c) for c in (timestamps.get("graph_chars") or [])
                            )
                            graph_times = tuple(
                                parse_graph_times(timestamps.get("graph_times"))
                            )
                        else:
                            graph_chars, graph_times = (), ()
                        duration = data.get("audio_duration")
                    pending = b""
                    if len(audio) % 2:
                        pending = audio[-1:]
                        audio = audio[:-1]
                    if not audio and not graph_chars:
                        continue
                    yield SpeechChunk(
                        utterance_id=request.utterance_id,
                        segment_id=request.segment_id,
                        sequence=sequence,
                        audio=audio,
                        sample_rate=sample_rate,
                        graph_chars=graph_chars,
                        graph_times=graph_times,
                        audio_duration=float(duration) if duration else None,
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
                        # duration, audio_timestamps?}.
                        payload = await response.aread()
                        try:
                            data = json.loads(payload)
                            audio = base64.b64decode(str(data.get("audio") or ""))
                        except (ValueError, TypeError) as exc:
                            self.failures += 1
                            raise SpeechProviderError(
                                f"Grok TTS returned an invalid JSON envelope: {exc}"
                            ) from None
                        timestamps = data.get("audio_timestamps")
                        graph_chars: tuple[str, ...] = ()
                        graph_times: tuple[tuple[float, float], ...] = ()
                        if isinstance(timestamps, dict):
                            graph_chars = tuple(
                                str(c) for c in (timestamps.get("graph_chars") or [])
                            )
                            graph_times = tuple(
                                parse_graph_times(timestamps.get("graph_times"))
                            )
                        duration = data.get("duration")
                        first = True
                        for offset in range(0, len(audio), chunk_bytes):
                            yield SpeechChunk(
                                utterance_id=request.utterance_id,
                                segment_id=request.segment_id,
                                sequence=sequence,
                                audio=audio[offset : offset + chunk_bytes],
                                sample_rate=sample_rate,
                                graph_chars=graph_chars if first else (),
                                graph_times=graph_times if first else (),
                                audio_duration=float(duration) if first and duration else None,
                            )
                            sequence += 1
                            first = False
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
        self._timelines: dict[str, SpeechTimeline] = {}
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

    def timeline(self, utterance_id: str) -> SpeechTimeline | None:
        return self._timelines.get(utterance_id)

    async def stream(
        self, request: SpeechSynthesisRequest
    ) -> AsyncIterator[SpeechChunk]:
        """Yield deduplicated, ordered chunks unless cancelled.

        The provider stream is explicitly closed in ``finally`` so a
        cancelled utterance tears down its HTTP/WebSocket connection
        immediately instead of waiting for garbage collection.
        """
        provider_stream = self.provider.synthesize(request)
        timeline = self._timelines.setdefault(
            request.utterance_id, SpeechTimeline(request.text)
        )
        try:
            async for chunk in provider_stream:
                if chunk.utterance_id in self._cancelled:
                    raise SpeechCancelled(f"utterance {chunk.utterance_id} was cancelled")
                if chunk.graph_chars:
                    timeline.merge(
                        chunk.graph_chars,
                        chunk.graph_times,
                        duration=chunk.audio_duration,
                    )
                else:
                    timeline.note_duration(chunk.audio_duration)
                if not chunk.audio:
                    # Timing-only provider frame: merged above, nothing to play.
                    continue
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
        self._timelines.clear()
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
    "SpeechTimeline",
    "build_speech_provider",
    "parse_graph_times",
    "_pcm_silence",
]
