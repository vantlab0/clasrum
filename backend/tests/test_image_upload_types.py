"""Image upload types: PNG and JPEG/JPG (any casing) are accepted by the
lesson-creation DTO and transcoded to realtime-safe JPEG payloads."""
from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from app.contracts.dtos import CreateLessonRequest
from app.realtime.hub import LessonRealtimeHub


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), "blue").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _jpeg_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), "green").save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


@pytest.mark.parametrize(
    "mime",
    ["image/png", "image/jpeg", "image/jpg", "image/PNG", "image/JPEG"],
)
def test_create_lesson_accepts_png_jpeg_jpg(mime: str) -> None:
    payload = _png_b64() if "png" in mime.lower() else _jpeg_b64()
    request = CreateLessonRequest(
        topic="Optics",
        duration_minutes=20,
        images=[f"data:{mime};base64,{payload}"],
    )
    assert len(request.images) == 1


@pytest.mark.parametrize("builder", [_png_b64, _jpeg_b64])
def test_transcode_produces_jpeg_payload(builder) -> None:  # noqa: ANN001, ANN202
    mime = "image/png" if builder is _png_b64 else "image/jpeg"
    payload = LessonRealtimeHub._transcode_image_data_url(
        f"data:{mime};base64,{builder()}"
    )
    assert payload is not None
    raw = base64.b64decode(payload)
    assert raw[:2] == b"\xff\xd8", "transcoded payload is JPEG (provider-safe)"
