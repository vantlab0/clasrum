"""Central teaching methodology registry (see registry.py)."""
from app.teaching_profiles.registry import (  # noqa: F401
    LEGACY_PROFILE,
    OBJECTIVES,
    PROFILES,
    REGISTRY_VERSION,
    SUBJECTS,
    TeachingProfile,
    catalog,
    lesson_profile_metadata,
    objective_for_lesson,
    profile_for_lesson,
    resolve,
)

__all__ = [
    "LEGACY_PROFILE", "OBJECTIVES", "PROFILES", "REGISTRY_VERSION", "SUBJECTS",
    "TeachingProfile", "catalog", "lesson_profile_metadata",
    "objective_for_lesson", "profile_for_lesson", "resolve",
]
