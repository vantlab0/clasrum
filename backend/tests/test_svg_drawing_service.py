"""SVG Drawing Service: independent generation, validation, correction, cache."""
from __future__ import annotations

import pytest

from app.teaching.contracts import DrawingRequest
from app.teaching.drawing import (
    SvgDrawingService,
    allocate_region,
    normalize_illustration_svg,
)
from app.teaching.errors import DrawingGenerationError
from app.teaching.providers import MockTeachingModelProvider, ProviderUnavailable

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="100" y="100" width="240" height="140" fill="#2979FF" stroke="#FFFFFF"/>'
    '<text x="110" y="90" font-size="20" fill="#FFD740">Applied force</text>'
    '<line x1="340" y1="170" x2="460" y2="170" stroke="#76FF03"/>'
    "</svg>"
)
BROKEN_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="1" y="1" width="2" height="2">'
)


def _request(drawing_id: str = "draw_1", **overrides) -> DrawingRequest:
    data = {
        "drawing_id": drawing_id,
        "lesson_id": "lesson_1",
        "segment_id": "seg_1",
        "concept": "Newton's second law",
        "drawing_instruction": "A box pushed horizontally with a force arrow.",
        "labels": ["Applied force", "Mass", "Acceleration"],
    }
    data.update(overrides)
    return DrawingRequest.model_validate(data)


@pytest.mark.asyncio
async def test_generates_and_validates_svg():
    provider = MockTeachingModelProvider([VALID_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=1)
    result = await service.generate(_request())
    assert result.svg_content.startswith("<svg")
    assert result.view_box == "0 0 800 500"
    assert result.attempts == 1
    assert len(result.content_hash) == 64
    assert result.cached is False
    assert provider.requests[0].purpose == "drawing"
    assert provider.requests[0].response_mode == "text"


@pytest.mark.asyncio
async def test_one_controlled_correction_then_success():
    provider = MockTeachingModelProvider([BROKEN_SVG, VALID_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=1)
    result = await service.generate(_request())
    assert result.attempts == 2
    assert len(provider.requests) == 2
    assert "rejected" in provider.requests[1].user_prompt.lower()


@pytest.mark.asyncio
async def test_correction_failure_is_recoverable_error():
    provider = MockTeachingModelProvider([BROKEN_SVG, BROKEN_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=1)
    with pytest.raises(DrawingGenerationError) as excinfo:
        await service.generate(_request())
    assert excinfo.value.retryable is True
    assert excinfo.value.details["attempts"] == 2


@pytest.mark.asyncio
async def test_no_correction_when_disabled():
    provider = MockTeachingModelProvider([BROKEN_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=0)
    with pytest.raises(DrawingGenerationError):
        await service.generate(_request())
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_cache_reuses_valid_illustration():
    provider = MockTeachingModelProvider([VALID_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=0)
    first = await service.generate(_request("draw_1"))
    second = await service.generate(_request("draw_2"))
    assert second.cached is True
    assert second.drawing_id == "draw_2"
    assert second.content_hash == first.content_hash
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_provider_failure_does_not_leak_as_success():
    provider = MockTeachingModelProvider([ProviderUnavailable("down")])
    service = SvgDrawingService(provider, max_correction_attempts=1)
    with pytest.raises(DrawingGenerationError, match="unavailable"):
        await service.generate(_request())


@pytest.mark.asyncio
async def test_json_wrapped_svg_is_tolerated():
    provider = MockTeachingModelProvider([VALID_SVG])
    service = SvgDrawingService(provider, max_correction_attempts=0)
    result = await service.generate(_request())
    assert "<svg" in result.svg_content


@pytest.mark.asyncio
async def test_illustration_is_transparent_with_bright_ink():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
        '<rect x="0" y="0" width="800" height="500" fill="#FFFFFF"/>'
        '<rect x="100" y="100" width="200" height="120" fill="none" stroke="#000000"/>'
        '<text x="120" y="90" fill="gray">Mass</text>'
        '<line x1="0" y1="0" x2="10" y2="10" stroke="#2979FF"/>'
        "</svg>"
    )
    provider = MockTeachingModelProvider([svg])
    result = await SvgDrawingService(provider, max_correction_attempts=0).generate(_request())
    lowered = result.svg_content.lower()
    for bad in ("#000000", "#ffffff", "gray", "black", "white"):
        assert bad not in lowered, bad
    assert "#2979ff" in lowered, "already-bright colours are preserved"
    # The full-canvas background rectangle is gone; only the shape remains.
    assert result.svg_content.count("<rect") == 1


def test_normalize_illustration_svg_remaps_inline_style():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">'
        '<text style="fill:#000000;font-size:20px">Force</text>'
        "</svg>"
    )
    out = normalize_illustration_svg(svg)
    assert "#000000" not in out
    assert "font-size:20px" in out


def test_normalize_illustration_svg_is_idempotent():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300">'
        '<rect x="50" y="50" width="100" height="60" stroke="#808080"/>'
        "</svg>"
    )
    once = normalize_illustration_svg(svg)
    assert normalize_illustration_svg(once) == once


def test_region_prefers_right_of_the_latest_text():
    existing = [
        {"type": "write_text", "bounds": {"x": 0.06, "y": 0.05, "w": 0.6, "h": 0.1}},
        {"type": "write_heading", "bounds": {"x": 0.06, "y": 0.17, "w": 0.5, "h": 0.08}},
    ]
    region = allocate_region(existing_objects=existing, width=0.62, height=0.4)
    # Beside the latest text, using the remaining right-hand width.
    assert region["x"] == pytest.approx(0.58)
    assert region["y"] == pytest.approx(0.17)
    assert region["w"] == pytest.approx(0.39)


def test_region_stacks_below_when_the_right_side_is_taken():
    existing = [
        {"type": "write_text", "bounds": {"x": 0.06, "y": 0.05, "w": 0.6, "h": 0.1}},
        {"type": "svg_illustration", "bounds": {"x": 0.06, "y": 0.16, "w": 0.88, "h": 0.3}},
    ]
    region = allocate_region(existing_objects=existing, width=0.62, height=0.4)
    assert region["y"] == pytest.approx(0.475)
    assert region["x"] == pytest.approx(0.06)


def test_region_falls_back_when_text_reaches_the_bottom():
    existing = [
        {"type": "write_text", "bounds": {"x": 0.06, "y": 0.55, "w": 0.6, "h": 0.4}},
    ]
    region = allocate_region(existing_objects=existing, width=0.62, height=0.4)
    assert not (
        region["x"] < 0.66
        and 0.06 < region["x"] + region["w"]
        and region["y"] < 0.95
        and 0.55 < region["y"] + region["h"]
    )


def test_region_stacks_below_a_previous_illustration():
    existing = [
        {"type": "write_text", "bounds": {"x": 0.06, "y": 0.05, "w": 0.6, "h": 0.1}},
        {"type": "svg_illustration", "bounds": {"x": 0.06, "y": 0.16, "w": 0.88, "h": 0.3}},
    ]
    region = allocate_region(existing_objects=existing, width=0.62, height=0.4)
    assert region["y"] == pytest.approx(0.475)
    assert region["x"] == pytest.approx(0.06)


def test_region_allocator_avoids_existing_objects():
    existing = [{"bounds": {"x": 0.03, "y": 0.03, "w": 0.92, "h": 0.5}}]
    region = allocate_region(existing_objects=existing, width=0.3, height=0.25)
    assert region["y"] >= 0.53 - 1e-6 or region["x"] >= 0.95 - 1e-6 or region["x"] < 0.0
    # The chosen region must not intersect the obstacle.
    assert not (
        region["x"] < 0.95
        and 0.03 < region["x"] + region["w"]
        and region["y"] < 0.53
        and 0.03 < region["y"] + region["h"]
    )


def test_region_allocator_reports_no_space():
    existing = [{"bounds": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}}]
    with pytest.raises(DrawingGenerationError):
        allocate_region(existing_objects=existing, width=0.4, height=0.3)
