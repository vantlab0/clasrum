"""AI-assisted helpers that do not own lesson state."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.contracts import dtos
from app.core import errors
from app.core.deps import CurrentStudent
from app.learning_context import (
    describe_images_detailed,
    generate_learning_description,
)
from app.lesson_config.service import generate_lesson_config

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/learning-context", response_model=dtos.LearningContextResponse)
async def learning_context(
    payload: dtos.LearningContextRequest,
    student: CurrentStudent,  # noqa: ARG001 - authenticated students only
    settings: Settings = Depends(get_settings),
) -> dtos.LearningContextResponse:
    """Draft topic-specific teaching context for the Home lesson sheet."""
    description = await generate_learning_description(
        payload.topic,
        payload.learning_level,
        settings,
        feature=payload.feature,
        images=payload.images,
    )
    return dtos.LearningContextResponse(description=description)


@router.post("/describe-images", response_model=dtos.LearningContextResponse)
async def describe_images_endpoint(
    payload: dtos.DescribeImagesRequest,
    student: CurrentStudent,  # noqa: ARG001 - authenticated students only
    settings: Settings = Depends(get_settings),
) -> dtos.LearningContextResponse:
    """Convert attached image(s) to a text equivalent (LaTeX for math/
    physics) via the vision model, plus a short generated lesson title.
    The returned text replaces the lesson description; raw images are then
    not sent to the realtime model."""
    title, description = await describe_images_detailed(payload.images, settings)
    if description is None:
        raise errors.ApiError(
            503,
            "image_description_unavailable",
            "Could not describe the image(s) right now. You can still attach them and the tutor will receive the images directly.",
            retryable=True,
        )
    return dtos.LearningContextResponse(description=description, title=title)

@router.post("/lesson-config", response_model=dtos.LessonConfigSuggestResponse)
async def lesson_config_suggest(
    payload: dtos.LessonConfigSuggestRequest,
    student: CurrentStudent,  # noqa: ARG001 - authenticated students only
    settings: Settings = Depends(get_settings),
) -> dtos.LessonConfigSuggestResponse:
    """Suggest a structured lesson configuration for the setup wizard."""
    result = await generate_lesson_config(
        topic=payload.topic,
        description=payload.description,
        learning_level=payload.learning_level,
        settings=settings,
    )
    return dtos.LessonConfigSuggestResponse(**result)

