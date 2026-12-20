"""Typed provider errors shared by the Qwen Flash adapter and DRAW pipeline."""
from __future__ import annotations

from typing import Any


class ProviderError(Exception):
    """Base provider failure with a stable machine code."""

    code = "provider_error"
    retryable = True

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


__all__ = [
    "ProviderBadOutput",
    "ProviderError",
    "ProviderNotConfigured",
    "ProviderRateLimited",
    "ProviderTimeout",
    "ProviderUnavailable",
]
