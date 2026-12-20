"""Minimal in-process sliding-window rate limiter.

Used on money-adjacent endpoints (checkout, store verification, admin credit
adjustment). It is intentionally dependency-free; a multi-worker deployment
should back the same interface with Redis instead of per-process memory.
"""
from __future__ import annotations

import threading
import time
from collections import deque

from app.core import errors


class SlidingWindowLimiter:
    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max(1, int(max_calls))
        self.window_seconds = max(1.0, float(window_seconds))
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            events = self._events.setdefault(key, deque())
            cutoff = current - self.window_seconds
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= self.max_calls:
                return False
            events.append(current)
            # Bound memory for abandoned keys.
            if len(self._events) > 4096:
                for stale in [k for k, v in self._events.items() if not v][:1024]:
                    self._events.pop(stale, None)
            return True

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


_LIMITERS: dict[tuple[str, int, int], SlidingWindowLimiter] = {}
_LIMITERS_LOCK = threading.Lock()


def check_rate_limit(
    scope: str,
    key: str,
    *,
    max_calls: int = 20,
    window_seconds: int = 60,
) -> None:
    """Raise the stable 429 envelope when [key] exceeds the window."""
    with _LIMITERS_LOCK:
        limiter = _LIMITERS.get((scope, max_calls, window_seconds))
        if limiter is None:
            limiter = SlidingWindowLimiter(max_calls, window_seconds)
            _LIMITERS[(scope, max_calls, window_seconds)] = limiter
    if not limiter.allow(f"{scope}:{key}"):
        raise errors.rate_limited("Too many billing requests. Please wait a moment.")


def reset_rate_limits() -> None:
    """Test helper."""
    with _LIMITERS_LOCK:
        for limiter in _LIMITERS.values():
            limiter.reset()


__all__ = ["SlidingWindowLimiter", "check_rate_limit", "reset_rate_limits"]
