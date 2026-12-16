"""Self-hosted student speech transcription with Whisper.cpp.

Student audio (PCM16 mono from Flutter) never leaves the backend infrastructure:

    PCM16 -> resample to 16 kHz -> WAV -> whisper.cpp (local process) -> text

The transcriber is a small internal interface (`SpeechTranscriber`) so the
implementation can be replaced later without changing the Session
Orchestrator. There is no external ASR provider, no API key and no HTTP
transcription request anywhere in this module.
"""
from __future__ import annotations

import array
import asyncio
import io
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.config import Settings, get_settings
from app.teaching.errors import (
    TranscriptionError,
    TranscriptionTimeout,
    TranscriptionUnavailable,
)

logger = logging.getLogger(__name__)

#: Whisper.cpp expects 16 kHz 16-bit mono WAV input.
WHISPER_SAMPLE_RATE = 16000
MAX_TURN_SECONDS = 120
MIN_AUDIO_SECONDS = 0.05
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 48000
_TIMESTAMP_RE = re.compile(r"^\[[^\]]*\]\s*")
_NON_SPEECH_RE = re.compile(r"^[\[(](?:blank_audio|silence|music|inaudible|no speech)[\])]$", re.IGNORECASE)


@dataclass(frozen=True)
class TranscriptionRequest:
    audio: bytes
    sample_rate: int = WHISPER_SAMPLE_RATE
    language: str | None = "en"
    lesson_id: str = ""
    turn_id: str = field(default_factory=lambda: f"turn_{uuid.uuid4().hex}")
    prompt: str | None = None


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    language: str | None
    turn_id: str
    provider: str
    duration_ms: float = 0.0
    latency_ms: float = 0.0


@dataclass
class TranscriptionMetrics:
    """Internal metrics (no external API cost: Whisper runs locally)."""

    requests: int = 0
    audio_seconds: float = 0.0
    failures: int = 0
    total_latency_ms: float = 0.0

    @property
    def average_latency_ms(self) -> float:
        completed = self.requests - self.failures
        return (self.total_latency_ms / completed) if completed > 0 else 0.0

    def to_usage(self) -> dict[str, float]:
        return {
            "requests": float(self.requests),
            "audio_seconds": self.audio_seconds,
            "failures": float(self.failures),
        }

    def to_detail(self) -> dict[str, float]:
        return {
            "average_latency_ms": round(self.average_latency_ms, 2),
            "total_latency_ms": round(self.total_latency_ms, 2),
        }

    def snapshot(self) -> dict[str, float]:
        data = self.to_usage()
        data.update(self.to_detail())
        return data

    def reset(self) -> None:
        self.requests = 0
        self.audio_seconds = 0.0
        self.failures = 0
        self.total_latency_ms = 0.0


@runtime_checkable
class SpeechTranscriber(Protocol):
    """Minimal interface consumed by the Session Orchestrator."""

    name: str

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        ...


# ---------------------------------------------------------------------------
# audio helpers
# ---------------------------------------------------------------------------


def wav_bytes(pcm16: bytes, *, sample_rate: int, channels: int = 1) -> bytes:
    """Wrap raw little-endian PCM16 into an in-memory WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm16)
    return buffer.getvalue()


def resample_pcm16(pcm16: bytes, from_rate: int, to_rate: int = WHISPER_SAMPLE_RATE) -> bytes:
    """Linear-interpolation resample of mono PCM16 to Whisper's 16 kHz.

    Pure Python, bounded by the 120 s turn cap, no native dependency.
    """
    from_rate = int(from_rate)
    to_rate = int(to_rate)
    if from_rate <= 0 or to_rate <= 0:
        raise TranscriptionError("sample rate must be positive")
    usable = pcm16[: len(pcm16) - (len(pcm16) % 2)]
    if from_rate == to_rate or not usable:
        return usable
    samples = array.array("h")
    samples.frombytes(usable)
    if sys.byteorder != "little":  # pragma: no cover - x86/arm are little-endian
        samples.byteswap()
    count = len(samples)
    ratio = from_rate / to_rate
    out_count = max(1, int(round(count / ratio)))
    out = array.array("h")
    for index in range(out_count):
        source = index * ratio
        left = int(source)
        if left >= count - 1:
            out.append(samples[count - 1])
            continue
        fraction = source - left
        value = samples[left] * (1.0 - fraction) + samples[left + 1] * fraction
        out.append(int(max(-32768, min(32767, value))))
    if sys.byteorder != "little":  # pragma: no cover
        out.byteswap()
    return out.tobytes()


# ---------------------------------------------------------------------------
# whisper.cpp
# ---------------------------------------------------------------------------


def _resolve_binary(binary: str) -> str | None:
    if os.sep in binary or binary.startswith("."):
        path = Path(binary).expanduser()
        return str(path) if path.is_file() else None
    return shutil.which(binary)


def _clean_transcript(stdout: str) -> str:
    lines: list[str] = []
    for raw in (stdout or "").splitlines():
        line = _TIMESTAMP_RE.sub("", raw.strip()).strip()
        if not line or _NON_SPEECH_RE.match(line):
            continue
        lines.append(line)
    return " ".join(lines).strip()


class WhisperCppTranscriber:
    """Runs the local whisper.cpp CLI on a submitted student recording."""

    name = "whisper_cpp"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        binary: str | None = None,
        model_path: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._binary = binary or self.settings.whisper_binary
        self._model_path = model_path or self.settings.whisper_model_path
        self._timeout = float(
            timeout_seconds
            if timeout_seconds is not None
            else self.settings.whisper_timeout_seconds
        )
        self._threads = max(1, int(self.settings.whisper_threads))
        self._language = (self.settings.whisper_language or "en").strip() or "en"
        self._semaphore = asyncio.Semaphore(max(1, int(self.settings.whisper_max_concurrency)))
        self.metrics = TranscriptionMetrics()

    # -- configuration / health ------------------------------------------
    def _resolved(self) -> tuple[str | None, str | None]:
        return (
            _resolve_binary(self._binary),
            str(Path(self._model_path).expanduser()) if Path(self._model_path).expanduser().is_file() else None,
        )

    def health(self) -> dict[str, object]:
        """Cheap readiness probe (no model load, no process spawn)."""
        binary, model = self._resolved()
        return {
            "provider": self.name,
            "binary": self._binary,
            "binary_found": binary is not None,
            "resolved_binary": binary,
            "model_path": self._model_path,
            "model_found": model is not None,
            "language": self._language,
            "ready": binary is not None and model is not None,
        }

    # -- transcription ----------------------------------------------------
    def _validate(self, request: TranscriptionRequest) -> float:
        if request.sample_rate < MIN_SAMPLE_RATE or request.sample_rate > MAX_SAMPLE_RATE:
            raise TranscriptionError(
                f"unsupported sample rate {request.sample_rate}; expected "
                f"{MIN_SAMPLE_RATE}-{MAX_SAMPLE_RATE} Hz"
            )
        seconds = len(request.audio) / 2 / request.sample_rate
        if seconds > MAX_TURN_SECONDS:
            raise TranscriptionError(
                f"student turn is too long ({seconds:.0f}s > {MAX_TURN_SECONDS}s)"
            )
        return seconds

    async def _run_process(self, wav_path: str, language: str) -> str:
        binary, model = self._resolved()
        if binary is None:
            raise TranscriptionUnavailable(
                f"whisper.cpp binary {self._binary!r} was not found; install whisper.cpp "
                "and set WHISPER_BINARY"
            )
        if model is None:
            raise TranscriptionUnavailable(
                f"whisper.cpp model {self._model_path!r} was not found; download a "
                "ggml model and set WHISPER_MODEL_PATH"
            )
        command = [
            binary,
            "-m", model,
            "-f", wav_path,
            "-l", language,
            "-t", str(self._threads),
            "-nt",  # no timestamps
            "-np",  # no system prints
        ]
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise TranscriptionUnavailable(f"could not start whisper.cpp: {exc}") from exc
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise TranscriptionTimeout(
                f"whisper.cpp did not finish within {self._timeout:g}s"
            ) from None
        except asyncio.CancelledError:
            # Session teardown / interruption while transcribing: never leave an
            # orphan whisper process consuming CPU.
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        if process.returncode != 0:
            tail = (stderr or b"").decode("utf-8", "replace").strip()[-500:]
            raise TranscriptionError(
                f"whisper.cpp exited with code {process.returncode}: {tail or 'no stderr'}"
            )
        return _clean_transcript(stdout.decode("utf-8", "replace"))

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        started = time.monotonic()
        language = (request.language or self._language or "en").split("-")[0][:8]
        self.metrics.requests += 1
        try:
            seconds = self._validate(request)
        except TranscriptionError:
            self.metrics.failures += 1
            raise
        if not request.audio or seconds < MIN_AUDIO_SECONDS:
            # Empty/hair-thin recording: no process, no failure, clean empty text.
            return TranscriptionResult(
                text="",
                language=language,
                turn_id=request.turn_id,
                provider=self.name,
                duration_ms=seconds * 1000.0,
                latency_ms=(time.monotonic() - started) * 1000.0,
            )
        self.metrics.audio_seconds += seconds
        pcm16 = resample_pcm16(request.audio, request.sample_rate)
        payload = wav_bytes(pcm16, sample_rate=WHISPER_SAMPLE_RATE)
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        wav_path = handle.name
        try:
            handle.write(payload)
            handle.close()
            async with self._semaphore:
                text = await self._run_process(wav_path, language)
        except (TranscriptionError, TranscriptionTimeout, TranscriptionUnavailable):
            self.metrics.failures += 1
            self.metrics.total_latency_ms += (time.monotonic() - started) * 1000.0
            raise
        except Exception as exc:  # pragma: no cover - defensive process boundary
            self.metrics.failures += 1
            self.metrics.total_latency_ms += (time.monotonic() - started) * 1000.0
            raise TranscriptionError(f"whisper.cpp transcription failed: {exc}") from exc
        finally:
            try:
                os.unlink(wav_path)
            except OSError:  # pragma: no cover
                pass
        latency_ms = (time.monotonic() - started) * 1000.0
        self.metrics.total_latency_ms += latency_ms
        logger.info(
            "whisper.transcribed lesson=%s turn=%s audio=%.2fs latency=%.0fms words=%d",
            request.lesson_id,
            request.turn_id,
            seconds,
            latency_ms,
            len(text.split()),
        )
        return TranscriptionResult(
            text=text,
            language=language,
            turn_id=request.turn_id,
            provider=self.name,
            duration_ms=seconds * 1000.0,
            latency_ms=latency_ms,
        )


def build_transcriber(settings: Settings | None = None) -> SpeechTranscriber:
    """Factory used by the WebSocket bridge."""
    return WhisperCppTranscriber(settings or get_settings())


__all__ = [
    "MAX_TURN_SECONDS",
    "MIN_AUDIO_SECONDS",
    "SpeechTranscriber",
    "TranscriptionMetrics",
    "TranscriptionRequest",
    "TranscriptionResult",
    "WHISPER_SAMPLE_RATE",
    "WhisperCppTranscriber",
    "build_transcriber",
    "resample_pcm16",
    "wav_bytes",
]
