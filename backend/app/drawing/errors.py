"""Errors for the DRAW/illustration pipeline."""
from __future__ import annotations

from typing import Any


class DrawingError(Exception):
    code = "drawing_error"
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


class DrawingGenerationError(DrawingError):
    """A DRAW failed after the controlled correction attempt."""

    code = "drawing_failed"


class SvgValidationError(DrawingError):
    code = "invalid_svg"


__all__ = ["DrawingError", "DrawingGenerationError", "SvgValidationError"]
