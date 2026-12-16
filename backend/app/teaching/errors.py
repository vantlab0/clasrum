"""Error hierarchy for the segment-based teaching subsystem.

All errors are explicit and recoverable where the teaching session can keep
going.  The orchestrator never converts a provider failure into a fake
successful model response.
"""
from __future__ import annotations

from typing import Any


class TeachingError(Exception):
    """Base error carrying a stable machine code."""

    code = "teaching_error"
    retryable = False

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


class ContractValidationError(TeachingError):
    code = "invalid_contract"
    retryable = True


class ProviderError(TeachingError):
    code = "provider_error"
    retryable = True


class ProviderNotConfigured(ProviderError):
    code = "provider_not_configured"
    retryable = False


class ProviderUnavailable(ProviderError):
    code = "provider_unavailable"


class ProviderTimeout(ProviderError):
    code = "provider_timeout"


class ProviderRateLimited(ProviderError):
    code = "provider_rate_limited"


class ProviderBadOutput(ProviderError):
    code = "provider_bad_output"


class DrawingGenerationError(TeachingError):
    """A DRAW failed after the controlled correction attempt."""

    code = "drawing_failed"
    retryable = True


class SvgValidationError(TeachingError):
    code = "invalid_svg"
    retryable = True


class WriteValidationError(TeachingError):
    code = "invalid_write"
    retryable = True


class SpeechProviderError(TeachingError):
    code = "speech_provider_error"
    retryable = True


class SpeechProviderNotConfigured(SpeechProviderError):
    code = "speech_not_configured"
    retryable = False


class SpeechStreamUnavailable(SpeechProviderError):
    """Transport-level TTS failure before any audio; REST fallback is safe."""

    code = "speech_stream_unavailable"
    retryable = True


class SpeechCancelled(SpeechProviderError):
    code = "speech_cancelled"
    retryable = False


class TranscriptionError(TeachingError):
    code = "transcription_error"
    retryable = True


class TranscriptionUnavailable(TranscriptionError):
    code = "transcription_unavailable"
    retryable = False


class TranscriptionTimeout(TranscriptionError):
    code = "transcription_timeout"


class SessionStateError(TeachingError):
    code = "invalid_session_state"
    retryable = False


__all__ = [
    "ContractValidationError",
    "DrawingGenerationError",
    "ProviderBadOutput",
    "ProviderError",
    "ProviderNotConfigured",
    "ProviderRateLimited",
    "ProviderTimeout",
    "ProviderUnavailable",
    "SessionStateError",
    "SpeechCancelled",
    "SpeechProviderError",
    "SpeechProviderNotConfigured",
    "SpeechStreamUnavailable",
    "SvgValidationError",
    "TeachingError",
    "TranscriptionError",
    "TranscriptionTimeout",
    "TranscriptionUnavailable",
    "WriteValidationError",
]
