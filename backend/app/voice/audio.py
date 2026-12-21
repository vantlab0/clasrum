"""PCM16 helpers for microphone noise gating.

Grok Live Voice exposes no provider-side noise-reduction setting (the official
realtime schema has none), so Clasrum cleans the signal before forwarding it:
the Flutter recorder already enables platform echo cancellation and noise
suppression, and this adaptive gate zeroes low-energy frames while keeping the
frame cadence intact (the VAD still sees silence, so turn boundaries work).

The gate never touches frames while a student turn is already open: quiet parts
inside real speech must reach the model unchanged.
"""
from __future__ import annotations

import math
import struct

#: Hard floor/ceiling for the adaptive noise estimate (RMS of PCM16 samples).
MIN_FLOOR = 20.0
MAX_FLOOR = 500.0
#: A frame is speech when it exceeds max(absolute, floor * multiplier).
ABSOLUTE_SPEECH = 140.0
FLOOR_MULTIPLIER = 2.5


def pcm16_rms(data: bytes) -> float:
    """Root-mean-square level of little-endian PCM16 mono bytes."""
    usable = len(data) - (len(data) % 2)
    if usable <= 0:
        return 0.0
    samples = struct.unpack(f"<{usable // 2}h", data[:usable])
    if not samples:
        return 0.0
    total = 0
    for sample in samples:
        total += int(sample) * int(sample)
    return math.sqrt(total / len(samples))


def silence_like(data: bytes) -> bytes:
    """Same-length zeroed PCM16 (preserves frame timing for the VAD)."""
    return b"\x00" * len(data)


class AdaptiveNoiseGate:
    """Tracks the ambient floor and decides whether a frame carries speech."""

    def __init__(self) -> None:
        self.floor = 60.0

    @property
    def threshold(self) -> float:
        return max(ABSOLUTE_SPEECH, self.floor * FLOOR_MULTIPLIER)

    def observe_noise(self, level: float) -> None:
        if level <= 0:
            return
        # Slow adaptation only when the frame is near the floor: loud speech
        # must not drag the noise estimate up.
        if level < self.floor * 1.8:
            self.floor = 0.98 * self.floor + 0.02 * level
            self.floor = min(MAX_FLOOR, max(MIN_FLOOR, self.floor))

    def process(self, data: bytes, *, force_forward: bool = False) -> tuple[bytes, float, bool]:
        """Return (bytes_to_forward, level, is_speech)."""
        level = pcm16_rms(data)
        self.observe_noise(level)
        is_speech = level >= self.threshold
        if force_forward or is_speech:
            return data, level, is_speech
        return silence_like(data), level, False


__all__ = [
    "ABSOLUTE_SPEECH",
    "AdaptiveNoiseGate",
    "FLOOR_MULTIPLIER",
    "pcm16_rms",
    "silence_like",
]
