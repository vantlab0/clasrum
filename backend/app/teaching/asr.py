"""Student speech recognition (ASR) provider abstraction.

ASR is independent of the teaching model and of TTS: the bridge captures the
student's PCM16 turn, calls the configured provider once, and feeds the
resulting text into the interruption state machine.

The HTTP adapter targets an OpenAI-compatible ``/audio/transcriptions``
endpoint (Qwen-ASR or any compatible provider), so the provider can be replaced
without touching the orchestrator.
"""
from __future__ import annotations

import io
import logging
import uuid
import wave
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import httpx

from app.config import Settings, get_settings
from app.teaching.errors import AsrProviderError, AsrProviderNotConfigured

logger = logging.getLogger(__name__)

MAX_TURN_SECONDS = 120


@dataclass(frozen=True)
class AsrRequest:
    audio: bytes
    sample_rate: int = 16000
    language: str | None = None
    lesson_id: str = ""
    turn_id: str = field(default_factory=lambda: f"turn_{uuid.uuid4().hex}")
    prompt: str | None = None


@dataclass(frozen=True)
class AsrResult:
    text: str
    language: str | None
    turn_id: str
    provider: str
    duration_ms: float = 0.0
    confidence: float | None = None


@runtime_checkable
class SpeechRecognitionProvider(Protocol):
    name: str

    async def transcribe(self, request: AsrRequest) -> AsrResult:
        ...


def wav_bytes(pcm16: bytes, *, sample_rate: int, channels: int = 1) -> bytes:
    """Wrap raw PCM16 LE mono/stereo into an in-memory WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm16)
    return buffer.getvalue()


class HttpAsrProvider:
    """OpenAI-compatible transcription endpoint (Qwen-ASR by default)."""

    name = "http_asr"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._transport = transport
        self.requests = 0
        self.failures = 0
        self.audio_seconds = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.settings.effective_asr_api_key.strip())

    def _endpoint(self) -> str:
        return self.settings.asr_base_url.rstrip("/") + "/audio/transcriptions"

    async def transcribe(self, request: AsrRequest) -> AsrResult:
        if not self.configured:
            raise AsrProviderNotConfigured("ASR is not configured (ASR_API_KEY / QWEN_API_KEY)")
        if not request.audio:
            return AsrResult(
                text="", language=request.language, turn_id=request.turn_id, provider=self.name
            )
        seconds = len(request.audio) / 2 / max(1, request.sample_rate)
        if seconds > MAX_TURN_SECONDS:
            raise AsrProviderError(f"student turn is too long ({seconds:.0f}s > {MAX_TURN_SECONDS}s)")
        self.requests += 1
        self.audio_seconds += seconds
        data: dict[str, str] = {"model": self.settings.asr_model}
        if request.language:
            data["language"] = request.language
        if request.prompt:
            data["prompt"] = request.prompt[:400]
        files = {
            "file": (
                "turn.wav",
                wav_bytes(request.audio, sample_rate=request.sample_rate),
                "audio/wav",
            )
        }
        kwargs = {"transport": self._transport} if self._transport is not None else {}
        try:
            async with httpx.AsyncClient(
                timeout=float(self.settings.asr_timeout_seconds), **kwargs
            ) as client:
                response = await client.post(
                    self._endpoint(),
                    headers={"Authorization": f"Bearer {self.settings.effective_asr_api_key}"},
                    data=data,
                    files=files,
                )
            if response.status_code >= 400:
                self.failures += 1
                raise AsrProviderError(
                    f"ASR returned HTTP {response.status_code}: {response.text[:300]}"
                )
            payload = response.json()
            if not isinstance(payload, dict):
                raise AsrProviderError("ASR returned a non-object response")
            text = str(payload.get("text") or "").strip()
            language = payload.get("language") or request.language
            return AsrResult(
                text=text,
                language=str(language) if language else None,
                turn_id=request.turn_id,
                provider=self.name,
                duration_ms=seconds * 1000.0,
            )
        except httpx.HTTPError as exc:
            self.failures += 1
            raise AsrProviderError(f"ASR request failed: {exc}") from exc
        except ValueError as exc:
            self.failures += 1
            raise AsrProviderError(f"ASR returned invalid JSON: {exc}") from exc


class MockAsrProvider:
    """Test provider replaying queued transcripts."""

    name = "mock_asr"

    def __init__(self, transcripts: list[str | Exception] | None = None) -> None:
        self.transcripts: list[str | Exception] = list(transcripts or [])
        self.requests: list[AsrRequest] = []

    def queue(self, *items: str | Exception) -> "MockAsrProvider":
        self.transcripts.extend(items)
        return self

    async def transcribe(self, request: AsrRequest) -> AsrResult:
        self.requests.append(request)
        if not self.transcripts:
            raise AsrProviderError("mock ASR has no queued transcript")
        item = self.transcripts.pop(0)
        if isinstance(item, Exception):
            raise item
        return AsrResult(
            text=item,
            language=request.language or "en",
            turn_id=request.turn_id,
            provider=self.name,
            duration_ms=len(request.audio) / 2 / max(1, request.sample_rate) * 1000.0,
        )


def build_asr_provider(settings: Settings | None = None) -> SpeechRecognitionProvider:
    resolved = settings or get_settings()
    if resolved.asr_provider == "mock":
        return MockAsrProvider()
    return HttpAsrProvider(resolved)


__all__ = [
    "AsrRequest",
    "AsrResult",
    "HttpAsrProvider",
    "MAX_TURN_SECONDS",
    "MockAsrProvider",
    "SpeechRecognitionProvider",
    "build_asr_provider",
    "wav_bytes",
]
