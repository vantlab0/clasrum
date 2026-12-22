"""Public Teaching Methodology catalog (names and ids only)."""
from __future__ import annotations

from fastapi import APIRouter

from app.core.deps import CurrentStudent
from app.teaching_profiles import registry

router = APIRouter(prefix="/teaching-profiles", tags=["teaching"])


@router.get("")
async def teaching_profile_catalog(student: CurrentStudent) -> dict:
    """Subjects, methodologies and objectives for the lesson setup UI.

    Only display metadata is returned: no system prompts, policies or internal
    instructions.
    """
    return registry.catalog()
