"""Qwen Flash SVG drawing service: validation, correction, cache, palette."""
from __future__ import annotations

import pytest

from app.config import Settings
from app.drawing.contracts import DrawingRequest
from app.drawing.errors import DrawingGenerationError
from app.drawing.service import (
    SvgDrawingService,
    normalize_illustration_svg,
    svg_content_hash,
)
from app.providers.errors import ProviderUnavailable
from app.providers.qwen_flash import MockModelProvider

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<line x1="20" y1="20" x2="300" y2="200" stroke="#00D9FF" stroke-width="4"/>'
    '<text x="40" y="240" fill="#FFD740" font-size="24">Force</text>'
    "</svg>"
)


def _request() -> DrawingRequest:
    return DrawingRequest(
        drawing_id="draw_1",
        lesson_id="lesson_1",
        concept="Newton's second law",
        drawing_instruction="A box pushed by an arrow labelled Force.",
        labels=["Force"],
    )


def _service(provider, **overrides) -> SvgDrawingService:
    settings = Settings(drawing_max_correction_attempts=1, drawing_cache_size=4, **overrides)
    return SvgDrawingService(provider, settings=settings)


async def test_valid_svg_is_returned_and_cached() -> None:
    provider = MockModelProvider([VALID_SVG])
    service = _service(provider)
    result = await service.generate(_request())
    assert result.svg_content.startswith("<svg")
    assert result.content_hash == svg_content_hash(result.svg_content)
    assert result.attempts == 1
    assert result.cached is False
    # Second call is served from the cache without another provider request.
    again = await service.generate(_request())
    assert again.cached is True
    assert len(provider.requests) == 1


async def test_invalid_svg_gets_exactly_one_correction() -> None:
    provider = MockModelProvider(["not an svg at all", VALID_SVG])
    service = _service(provider)
    result = await service.generate(_request())
    assert result.attempts == 2
    assert len(provider.requests) == 2
    assert "previous SVG was rejected" in provider.requests[1].user_prompt


async def test_persistent_invalid_svg_fails_after_the_controlled_retry() -> None:
    provider = MockModelProvider(["bad one", "bad two", "bad three"])
    service = _service(provider)
    with pytest.raises(DrawingGenerationError):
        await service.generate(_request())
    assert len(provider.requests) == 2  # initial + one correction


async def test_provider_failure_becomes_drawing_error() -> None:
    provider = MockModelProvider([ProviderUnavailable("down")])
    service = _service(provider)
    with pytest.raises(DrawingGenerationError):
        await service.generate(_request())


def test_normalization_removes_background_and_light_ink() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
        '<rect x="0" y="0" width="800" height="500" fill="#FFFFFF"/>'
        '<circle cx="100" cy="100" r="30" stroke="#f2f2ec" fill="#ffffff"/>'
        '<line x1="0" y1="0" x2="1" y2="1" stroke="#1F1F1F"/>'
        "</svg>"
    )
    normalized = normalize_illustration_svg(svg)
    assert "<rect" not in normalized
    assert "#f2f2ec" not in normalized.lower()
    assert "#ffffff" not in normalized.lower()
    # dark ink is fine on whiteboard
    assert "#1F1F1F" in normalized
    assert "#" in normalized


def test_normalization_remaps_light_chalk_neutrals_for_whiteboard() -> None:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
        '<line x1="10" y1="10" x2="90" y2="90" stroke="#f2f2ec" stroke-width="2"/>'
        '<text x="20" y="40" fill="#d8d8d0">Label</text>'
        "</svg>"
    )
    normalized = normalize_illustration_svg(svg)
    assert "#f2f2ec" not in normalized.lower()
    assert "#d8d8d0" not in normalized.lower()
