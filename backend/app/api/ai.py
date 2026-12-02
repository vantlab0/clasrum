"""AI-assisted helpers that do not own lesson state."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.contracts import dtos
from app.core.deps import CurrentStudent
from app.learning_context import generate_learning_description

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
