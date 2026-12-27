"""Aggregate API router mounted by ``app.main`` under ``settings.api_prefix``."""
from fastapi import APIRouter

from app.api import (
    ai,
    auth,
    billing,
    benchmark,
    images,
    lessons,
    me,
    notes,
    rooms,
    subscription,
    teaching_profiles,
    uploads,
    webhooks,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(lessons.router)
api_router.include_router(notes.router)
api_router.include_router(rooms.router)
api_router.include_router(teaching_profiles.router)
api_router.include_router(billing.router)
api_router.include_router(billing.webhook_router)
api_router.include_router(ai.router)
api_router.include_router(uploads.router)
api_router.include_router(subscription.router)
api_router.include_router(webhooks.router)
api_router.include_router(images.router)
api_router.include_router(benchmark.router)

__all__ = ["api_router"]
