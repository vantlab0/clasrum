"""Lesson roadmap generation with Qwen 3.7 Flash.

The roadmap is the coarse teaching plan (sections).  It is generated once per
lesson (or when the student changes goals) and stored so segment generation
never re-plans the whole lesson.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.teaching.contracts import (
    ID_PATTERN,
    LessonRoadmap,
    RoadmapSection,
)
from app.teaching.errors import ContractValidationError, ProviderError
from app.teaching.prompts import ROADMAP_SCHEMA, ROADMAP_SYSTEM_PROMPT, roadmap_user_prompt
from app.teaching.providers import ModelRequest, TeachingModelProvider

logger = logging.getLogger(__name__)

_ID_RE = re.compile(ID_PATTERN)
_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")
MAX_ROADMAP_ATTEMPTS = 2


@dataclass(frozen=True)
class RoadmapRequest:
    lesson_id: str
    topic: str
    learning_level: str = "high_school"
    duration_minutes: int = 20
    learning_description: str | None = None
    memory_summary: str | None = None


def _clean_id(value: Any, fallback: str) -> str:
    candidate = str(value or "").strip()
    if _ID_RE.match(candidate):
        return candidate[:64]
    return fallback[:64]


def _slug(value: str, fallback: str) -> str:
    slug = _SLUG_RE.sub("_", (value or "").strip().lower()).strip("_")
    return (slug or fallback)[:40]


def normalize_roadmap(raw: dict[str, Any], request: RoadmapRequest) -> LessonRoadmap:
    """Trust only shape: ids, ownership and counts are corrected server-side."""
    sections_raw = raw.get("sections")
    if not isinstance(sections_raw, list) or not sections_raw:
        raise ContractValidationError("roadmap must contain a non-empty sections list")
    sections: list[RoadmapSection] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(sections_raw[:12]):
        if not isinstance(item, dict):
            continue
        fallback = f"s{index + 1}_{_slug(str(item.get('title') or ''), 'section')}"
        section_id = _clean_id(item.get("id"), fallback)
        while section_id in seen_ids:
            section_id = f"{section_id[:56]}_{index + 1}"
        seen_ids.add(section_id)
        objectives = [
            str(objective)[:300]
            for objective in (item.get("objectives") or [])
            if str(objective).strip()
        ][:8]
        try:
            sections.append(
                RoadmapSection(
                    id=section_id,
                    title=str(item.get("title") or f"Section {index + 1}")[:300],
                    objectives=objectives,
                    estimated_minutes=int(item.get("estimated_minutes") or 5),
                )
            )
        except (ValidationError, TypeError, ValueError) as exc:
            raise ContractValidationError(f"invalid roadmap section {index}: {exc}") from None
    if not sections:
        raise ContractValidationError("roadmap contained no usable sections")
    return LessonRoadmap(
        id=_clean_id(raw.get("id"), f"roadmap_{uuid.uuid4().hex[:24]}"),
        lesson_id=request.lesson_id,
        topic=request.topic[:500],
        learning_level=request.learning_level,
        sections=sections,
        version=1,
    )


class LessonPlanner:
    """Generates and validates the coarse roadmap."""

    def __init__(self, provider: TeachingModelProvider) -> None:
        self.provider = provider

    async def generate(self, request: RoadmapRequest) -> LessonRoadmap:
        feedback = ""
        last_error: Exception | None = None
        for attempt in range(1, MAX_ROADMAP_ATTEMPTS + 1):
            try:
                response = await self.provider.complete(
                    ModelRequest(
                        purpose="planning",
                        system_prompt=ROADMAP_SYSTEM_PROMPT,
                        user_prompt=roadmap_user_prompt(
                            topic=request.topic,
                            learning_level=request.learning_level,
                            duration_minutes=request.duration_minutes,
                            learning_description=request.learning_description,
                            memory_summary=request.memory_summary,
                            lesson_id=request.lesson_id,
                        )
                        + "\n\nReturn ONE JSON object with this shape:\n"
                        + json.dumps(ROADMAP_SCHEMA, ensure_ascii=False)
                        + feedback,
                        schema_name="lesson_roadmap",
                        json_schema=ROADMAP_SCHEMA,
                        temperature=0.3,
                        max_tokens=2400,
                    )
                )
                roadmap = normalize_roadmap(response.content, request)
                logger.info(
                    "roadmap.ready lesson=%s sections=%s attempt=%s",
                    request.lesson_id,
                    len(roadmap.sections),
                    attempt,
                )
                return roadmap
            except (ContractValidationError, ProviderError) as exc:
                last_error = exc
                feedback = (
                    "\n\nYour previous roadmap was rejected: "
                    f"{exc.message[:400]}. Return a corrected roadmap JSON."
                )
                logger.info("roadmap.invalid attempt=%s error=%s", attempt, exc.message[:200])
        raise ContractValidationError(
            f"roadmap generation failed after {MAX_ROADMAP_ATTEMPTS} attempts: "
            f"{getattr(last_error, 'message', last_error)}"
        )


__all__ = ["LessonPlanner", "MAX_ROADMAP_ATTEMPTS", "RoadmapRequest", "normalize_roadmap"]
