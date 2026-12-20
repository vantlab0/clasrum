"""Aggregate API router mounted by ``app.main`` under ``settings.api_prefix``."""
from fastapi import APIRouter

from app.api import (
    ai,
    auth,
    billing,
    conversations,
    courses,
    images,
    lessons,
    me,
    notes,
    subscription,
    uploads,
    webhooks,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(lessons.router)
api_router.include_router(notes.router)
api_router.include_router(billing.router)
api_router.include_router(billing.webhook_router)
api_router.include_router(ai.router)
api_router.include_router(conversations.router)
api_router.include_router(courses.router)
api_router.include_router(uploads.router)
api_router.include_router(subscription.router)
api_router.include_router(webhooks.router)
api_router.include_router(images.router)

__all__ = ["api_router"]
