"""Segment-based AI teaching architecture.

Public surface
--------------
``contracts``     strict LessonSegment / roadmap / DRAW+WRITE contracts
``events``        backend-owned teaching event envelope + sequencing
``providers``     teaching-model adapter (Qwen 3.7 Flash)
``planner``       roadmap generation
``segments``      progressive segment generation + normalization
``drawing``       independent SVG Drawing Service
``writing``       structured WRITE service
``speech``        tutor speech provider abstraction (Grok TTS)
``asr``           student speech transcription (self-hosted Whisper.cpp)
``orchestrator``  Session Orchestrator (single source of lesson truth)
``session_board`` BoardExecutor bridge to the existing board engine
"""
from __future__ import annotations

from app.teaching.contracts import (
    BoardAcknowledgement,
    DrawOperation,
    DrawingRequest,
    DrawingResult,
    InterruptionFrame,
    LessonCursor,
    LessonRoadmap,
    LessonSegment,
    SegmentBatch,
    SpeechSpec,
    WriteOperation,
)
from app.teaching.events import (
    EventFactory,
    EventSequencer,
    InMemoryEventPublisher,
    TeachingEvent,
    TeachingEventPublisher,
)
from app.teaching.orchestrator import (
    LessonSetup,
    OrchestratorConfig,
    OrchestratorDeps,
    Phase,
    SessionOrchestrator,
)

__all__ = [
    "BoardAcknowledgement",
    "DrawOperation",
    "DrawingRequest",
    "DrawingResult",
    "EventFactory",
    "EventSequencer",
    "InMemoryEventPublisher",
    "InterruptionFrame",
    "LessonCursor",
    "LessonRoadmap",
    "LessonSegment",
    "LessonSetup",
    "OrchestratorConfig",
    "OrchestratorDeps",
    "Phase",
    "SegmentBatch",
    "SessionOrchestrator",
    "SpeechSpec",
    "TeachingEvent",
    "TeachingEventPublisher",
    "WriteOperation",
]
