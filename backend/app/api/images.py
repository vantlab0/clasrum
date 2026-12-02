"""Real educational image retrieval (never invented URLs; attribution included)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.config import Settings, get_settings
from app.core.deps import CurrentStudent
from app.images.service import search_images

router = APIRouter(prefix="/images", tags=["images"])


@router.get("/search")
async def search(
    student: CurrentStudent,
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(default=8, ge=1, le=24),
    settings: Settings = Depends(get_settings),
) -> dict:
    results = await search_images(q, settings, limit=limit)
    return {"query": q, "results": results, "count": len(results)}
