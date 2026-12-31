"""Pydantic v2 wire DTOs — the exact REST surface from docs/CONTRACTS.md §5.

Every key is ``snake_case``; timestamps serialise as RFC 3339 UTC with
milliseconds and a trailing ``Z``. Request DTOs validate shape while semantic
rules (password strength, consent, ownership) live in the routers/services so
they can raise the stable §7 error envelope.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Annotated, Any, Literal

from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator, model_validator

#: Pragmatic RFC 5321-ish check; ``email-validator`` is not a declared
#: dependency of this project so we validate locally.
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
_IMAGE_DATA_URL_RE = re.compile(
    r"^data:image/([a-z0-9.+-]+);base64,([A-Za-z0-9+/=_-]+)$", re.IGNORECASE
)
_MAX_IMAGE_DATA_URL_CHARS = 16 * 1024 * 1024

#: Accepted upload types -> canonical mime sent onward. Browsers/pickers
#: variously report jpg/jpeg/x-jpeg and png/x-png for the same bytes;
#: canonicalizing here stops a valid JPEG/PNG upload being rejected (or
#: mislabelled data URLs reaching the vision model) over naming variants.
_IMAGE_MIME_CANONICAL: dict[str, str] = {
    "jpeg": "jpeg",
    "jpg": "jpeg",
    "x-jpeg": "jpeg",
    "png": "png",
    "x-png": "png",
    "webp": "webp",
    "gif": "gif",
    "bmp": "bmp",
    "x-bmp": "bmp",
    "avif": "avif",
}


def _validate_image_data_urls(value: list[str] | None) -> list[str] | None:
    """Bound optional images before they reach a paid model endpoint.

    Accepts any common raster type (jpeg/jpg/png/webp/gif/bmp/avif and
    picker naming variants), standard or URL-safe base64, and rewrites each
    data URL with its canonical mime type.
    """
    if value is None:
        return None
    cleaned: list[str] = []
    for item in value[:4]:
        if not isinstance(item, str):
            raise ValueError("images must be base64 data URLs")
        match = _IMAGE_DATA_URL_RE.fullmatch(item.strip())
        if match is None:
            raise ValueError("images must be data:image/<type>;base64,... URLs")
        mime = _IMAGE_MIME_CANONICAL.get(match.group(1).lower())
        if mime is None:
            raise ValueError("unsupported image type")
        data = re.sub(r"\s+", "", match.group(2)).replace("-", "+").replace("_", "/")
        if len(data) > _MAX_IMAGE_DATA_URL_CHARS:
            raise ValueError("image is too large")
        cleaned.append(f"data:image/{mime};base64,{data}")
    return cleaned


def _iso_z(value: datetime | None) -> str | None:
    """RFC 3339 UTC with exactly millisecond precision and a ``Z`` suffix."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


UTCDateTime = Annotated[
    datetime, PlainSerializer(_iso_z, return_type=str, when_used="json")
]
OptUTCDateTime = Annotated[
    datetime | None, PlainSerializer(_iso_z, return_type=str | None, when_used="json")
]


class WireModel(BaseModel):
    """Base for all wire models; extras are rejected on requests, ignored on rows."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")


def normalize_email(value: str) -> str:
    return value.strip().lower()


# ---------------------------------------------------------------------------
# health / errors
# ---------------------------------------------------------------------------

class HealthResponse(WireModel):
    status: str
    version: str
    db: str
    qwen_configured: bool
    grok_configured: bool = False


class ErrorBody(WireModel):
    code: str
    message: str
    details: dict[str, Any] | None = None
    retryable: bool = False


class ErrorEnvelope(WireModel):
    error: ErrorBody


# ---------------------------------------------------------------------------
# auth / student
# ---------------------------------------------------------------------------

class Student(WireModel):
    id: str
    email: str
    display_name: str
    default_level: str
    default_duration_minutes: int
    preferences: dict[str, Any]
    created_at: UTCDateTime


class RegisterRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)
    # US launch is 18+ only (college/test-prep): account holder date of birth.
    birth_date: date

    @field_validator("birth_date")
    @classmethod
    def _must_be_18(cls, value: date) -> date:
        today = date.today()
        age = today.year - value.year - ((today.month, today.day) < (value.month, value.day))
        if age < 18:
            raise ValueError("You must be at least 18 years old to create an account")
        return value

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = normalize_email(value)
        if not _EMAIL_RE.match(value):
            raise ValueError("must be a valid email address")
        return value

    @field_validator("display_name")
    @classmethod
    def _trim_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("display_name must not blank")
        return value


class LoginRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        value = normalize_email(value)
        if not _EMAIL_RE.match(value):
            raise ValueError("must be a valid email address")
        return value


class TokenResponse(WireModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    student: Student


class UpdateMeRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    default_level: str | None = Field(default=None, min_length=1, max_length=32)
    default_duration_minutes: int | None = Field(default=None, ge=1, le=600)
    preferences: dict[str, Any] | None = None

    @field_validator("display_name")
    @classmethod
    def _trim_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("display_name must not blank")
        return value


class DeleteDataRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    confirm: bool = False

    @field_validator("confirm", mode="before")
    @classmethod
    def _confirm_must_be_bool(cls, value: Any) -> Any:
        if isinstance(value, str):
            raise ValueError("confirm must be a boolean true, not a string")
        return value


class DeleteDataResponse(WireModel):
    deleted: bool = True


# ---------------------------------------------------------------------------
# lessons
# ---------------------------------------------------------------------------

class CreateLessonRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    learning_level: str = Field(default="high_school", min_length=1, max_length=32)
    # Optional: when omitted, the server estimates lesson length with the
    # text model from topic/level/description (see estimate_lesson_duration).
    duration_minutes: int | None = Field(default=None, ge=1, le=600)
    subject: str | None = Field(default=None, max_length=120)
    # Images attached on Home (data URLs, max 4). Normally described to text
    # by the vision model (see images_described) and NOT delivered to the
    # realtime model as images; raw delivery remains the fallback.
    images: list[str] = Field(default_factory=list, max_length=4)
    # True when `description` already/textually replaces the attached images
    # (generated via /ai/describe-images and shown in the description area):
    # the server then skips its own describe call and drops the raw images.
    images_described: bool = False
    # Setup-drawer pill choice: "detailed" (greeting, then full explanation)
    # or "solution_only" (greeting, question on the board first, then straight
    # to the solution with no intuition/warm-up teaching).
    teaching_mode: Literal["solution_only", "detailed"] = "detailed"
    # Teaching Methodology Engine selections (validated against the registry;
    # unknown ids fall back safely there).
    subject_category: str | None = Field(default=None, max_length=64)
    teaching_methodology: str | None = Field(default=None, max_length=64)
    lesson_objective: str | None = Field(default=None, max_length=32)
    objective_mode: str | None = Field(default=None, max_length=32)
    student_question: str | None = Field(default=None, max_length=4000)
    # AI-generated lesson setup config (domain/category/subcategory/approach etc.).
    # Optional for backward compatibility; validated/sanitized by server when used.
    lesson_config: dict[str, Any] | None = None

    @field_validator("images", mode="before")
    @classmethod
    def _validate_images(cls, value: Any) -> Any:
        if value is None:
            return []
        return _validate_image_data_urls(list(value)) or []
    # Optional teaching context captured in the Home lesson-setup sheet. It is
    # stored on the lesson and injected into the realtime tutor's instructions.
    # Cap raised for vision-generated image descriptions (LaTeX transcriptions).
    description: str | None = Field(default=None, max_length=8000)

    @field_validator("topic")
    @classmethod
    def _trim_topic(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("topic must be at least 2 characters")
        return value

    @field_validator("subject")
    @classmethod
    def _trim_subject(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("description")
    @classmethod
    def _trim_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class LearningContextRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    learning_level: str | None = Field(default=None, max_length=32)
    #: Which feature is asking for the brief. Each gets its own prompt.
    feature: Literal["lesson", "flashcards", "quiz"] = "lesson"
    #: Optional data-URL images the model may use as grounding material.
    images: list[str] | None = Field(default=None, max_length=4)

    @field_validator("images")
    @classmethod
    def _validate_images(cls, value: list[str] | None) -> list[str] | None:
        return _validate_image_data_urls(value)

    @field_validator("topic")
    @classmethod
    def _trim_topic(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("topic must be at least 2 characters")
        return value


class LearningContextResponse(WireModel):
    description: str
    #: Short lesson title generated from attached image(s) (describe-images
    #: only); the client fills the Home title input with it when empty.
    title: str | None = None


class DescribeImagesRequest(WireModel):
    """Images (data URLs, max 4) to convert into a text equivalent."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    images: list[str] = Field(min_length=1, max_length=4)

    @field_validator("images")
    @classmethod
    def _validate_images(cls, value: list[str]) -> list[str]:
        validated = _validate_image_data_urls(list(value))
        if not validated:
            raise ValueError("at least one valid image is required")
        return validated

class LessonConfigSuggestRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    description: str | None = Field(default=None, max_length=8000)
    learning_level: str | None = Field(default=None, max_length=32)
    images: list[str] | None = Field(default=None, max_length=4)

    @field_validator("topic")
    @classmethod
    def _trim_topic(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("topic must be at least 2 characters")
        return value

    @field_validator("description")
    @classmethod
    def _trim_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("images")
    @classmethod
    def _validate_images(cls, value: list[str] | None) -> list[str] | None:
        return _validate_image_data_urls(value)


class LessonConfigSuggestResponse(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    subject_category: str
    subject: str
    domain: str
    category: str
    subcategory: str
    topic: str
    learning_focus: str
    teaching_methodology: str
    teaching_methodology_name: str | None = None
    teaching_approach: str
    lesson_objective: str
    objective_mode: str | None = None
    academic_level: str | None = None
    reasoning: str | None = None
    source: str = "ai"



class EndLessonRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    reason: str | None = Field(default=None, max_length=200)


class PlanConcept(WireModel):
    id: str
    title: str
    order: int = 0
    status: str = "pending"
    objectives: list[str] = Field(default_factory=list)
    estimated_minutes: int | None = None
    description: str = ""



class LessonPlan(WireModel):
    objectives: list[str] = Field(default_factory=list)
    concepts: list[PlanConcept] = Field(default_factory=list)
    # MiniGPT structured-plan additions (additive; optional).
    prerequisites: list[str] = Field(default_factory=list)
    teaching_stages: list[dict[str, Any]] = Field(default_factory=list)
    examples: list[dict[str, Any]] = Field(default_factory=list)
    understanding_checks: list[dict[str, Any]] = Field(default_factory=list)
    exercises: list[dict[str, Any]] = Field(default_factory=list)
    final_assessment: dict[str, Any] = Field(default_factory=dict)
    completion_criteria: list[str] = Field(default_factory=list)
    timing_budget: dict[str, Any] = Field(default_factory=dict)
    assessment_checkpoints: list[dict[str, Any]] = Field(default_factory=list)
    generated_by: str = "deterministic"
    topic: str | None = None
    subject: str | None = None


class TeachingState(WireModel):
    current_concept_id: str | None = None
    current_concept_title: str | None = None
    completed_concept_ids: list[str] = Field(default_factory=list)
    pending_concept_ids: list[str] = Field(default_factory=list)
    progress: float = 0.0
    understanding_score: float = 0.0
    assessment_results: list[dict[str, Any]] = Field(default_factory=list)
    recommended_action: str | None = None
    is_finished: bool = False


class LessonSummary(WireModel):
    id: str
    topic: str
    subject: str | None = None
    status: str
    learning_level: str
    duration_minutes: int
    progress: float
    current_concept: str | None = None
    mode: str = "topic_learning"
    started_at: OptUTCDateTime = None
    last_activity_at: OptUTCDateTime = None
    ended_at: OptUTCDateTime = None
    # Actual time spent live (connected seconds) and token usage recorded by
    # the realtime hub. ``total_tokens`` is the session's content tokens (new
    # tokens introduced; prompt counted once) shown to the user, while
    # ``billed_tokens``/input/output are Alibaba's billed sums (full history
    # re-read on every response).
    time_spent_seconds: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    billed_tokens: int = 0
    has_transcript: bool = False
    has_notes: bool = False
    board_revision: int = 0


class LessonDetail(LessonSummary):
    plan: LessonPlan = Field(default_factory=LessonPlan)
    teaching_state: TeachingState = Field(default_factory=TeachingState)
    elapsed_seconds: int = 0
    remaining_seconds: int = 0
    assessment_summary: str | None = None


class UpdateLessonRequest(WireModel):
    """Rename a saved session (only the fields the home modal edits)."""

    topic: str | None = Field(default=None, max_length=500)
    subject: str | None = Field(default=None, max_length=120)


class LessonListResponse(WireModel):
    items: list[LessonSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0
    # Aggregates over ALL of the student's lessons matching the list filter
    # (not just this page), for the home-screen totals strip.
    total_time_spent_seconds: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    total_billed_tokens: int = 0


# ---------------------------------------------------------------------------
# flashcards
# ---------------------------------------------------------------------------

class Flashcard(WireModel):
    id: str
    topic: str
    subject: str | None = None
    class_level: str | None = None
    question: str
    answer: str
    explanation: str | None = None
    order: int = 0


class FlashcardSet(WireModel):
    id: str
    topic: str
    subject: str | None = None
    class_level: str | None = None
    status: str = "ready"
    error: str | None = None
    created_at: OptUTCDateTime = None
    flashcards: list[Flashcard] = Field(default_factory=list)


class CreateFlashcardSetRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    note_id: str | None = Field(default=None, max_length=36)
    subject: str | None = Field(default=None, max_length=120)
    class_level: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=2000)
    card_count: int = Field(default=10, ge=1, le=50)

    @field_validator("description")
    @classmethod
    def _trim_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class FlashcardSetSummary(WireModel):
    id: str
    topic: str
    subject: str | None = None
    class_level: str | None = None
    status: str = "ready"
    flashcard_count: int
    created_at: OptUTCDateTime = None


class FlashcardSetListResponse(WireModel):
    items: list[FlashcardSetSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class FlashcardCreationResult(WireModel):
    flashcard_set_id: str
    flashcards_generated: int


# ---------------------------------------------------------------------------
# quiz
# ---------------------------------------------------------------------------


class QuizQuestionDTO(WireModel):
    question: str
    options: list[str]
    correct_index: int
    explanation: str | None = None


class QuizGenerationRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    question_count: int = Field(default=5, ge=1, le=20)
    duration_minutes: int = Field(default=5, ge=1, le=60)
    subject: str | None = Field(default=None, max_length=120)
    class_level: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=2000)
    #: Persist the generated quiz so Notes can reopen it and grading can be
    #: exact instead of the legacy index heuristic.
    save_attempt: bool = False
    note_id: str | None = Field(default=None, max_length=36)

    @field_validator("description")
    @classmethod
    def _trim_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class QuizGenerationResponse(WireModel):
    success: bool
    questions: list[QuizQuestionDTO]
    message: str | None = None
    attempt_id: str | None = None


class QuizResultsRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    question_indices: list[int]
    selected_options: list[int]
    time_taken_seconds: int
    #: When set, grade against the persisted questions and save the result.
    attempt_id: str | None = Field(default=None, max_length=36)


class QuizAttemptSummary(WireModel):
    id: str
    topic: str
    subject: str | None = None
    status: str = "ready"
    total_questions: int = 0
    correct_answers: int = 0
    percentage: int = 0
    created_at: UTCDateTime
    submitted_at: OptUTCDateTime = None


class QuizAttemptDetail(QuizAttemptSummary):
    questions: list[dict[str, Any]] = Field(default_factory=list)
    answers: list[dict[str, Any]] = Field(default_factory=list)
    time_taken_seconds: int = 0
    class_level: str | None = None
    lesson_id: str | None = None
    note_id: str | None = None


class QuizAttemptListResponse(WireModel):
    items: list[QuizAttemptSummary] = Field(default_factory=list)
    total: int = 0


class QuizResultsResponse(WireModel):
    success: bool
    total_questions: int
    correct_answers: int
    incorrect_answers: int
    percentage: int
    time_taken_seconds: int
    per_question: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# videos
# ---------------------------------------------------------------------------

class Video(WireModel):
    id: str  # YouTube video ID
    title: str
    description: str | None = None
    channel_title: str | None = None
    thumbnail_url: str | None = None
    view_count: int | None = None
    duration: str | None = None
    video_url: str | None = None  # watch URL (embedded player compatible)
    published_at: datetime | None = None


class VideoSearchRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    query: str = Field(min_length=2, max_length=500)
    subject: str | None = Field(default=None, max_length=120)
    class_level: str | None = Field(default=None, max_length=32)


class VideoSearchResult(WireModel):
    video_id: str
    title: str
    description: str | None = None
    channel_title: str | None = None
    thumbnail_url: str | None = None
    view_count: int | None = None
    duration: str | None = None
    published_at: datetime | None = None


class VideoSearchResponse(WireModel):
    query: str
    refined_query: str | None = None
    videos: list[VideoSearchResult]
    total_found: int
    has_refinement: bool = False


class VideoWatchHistoryEntry(WireModel):
    video_id: str
    title: str
    thumbnail_url: str | None = None
    channel_title: str | None = None
    search_query: str
    watched_at: datetime


class VideoWatchHistoryResponse(WireModel):
    items: list[VideoWatchHistoryEntry]
    total: int


class VideoTrendingResponse(WireModel):
    videos: list[VideoSearchResult]
    region: str 



# ---------------------------------------------------------------------------
# board
# ---------------------------------------------------------------------------


class Position(WireModel):
    x: float
    y: float


class Size(WireModel):
    w: float
    h: float


class BoardElement(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    element_id: str
    type: str
    level: int = 2
    payload: dict[str, Any] = Field(default_factory=dict)
    position: Position | None = None
    size: Size | None = None
    style: str | None = None
    color: str | None = None
    created_sequence: int = 0
    updated_sequence: int | None = None
    removed_at_sequence: int | None = None
    animation: bool | dict[str, Any] | None = None


class BoardDocument(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    session_id: str
    revision: int = 0
    last_sequence: int = 0
    elements: list[BoardElement] = Field(default_factory=list)
    created_at: OptUTCDateTime = None
    updated_at: OptUTCDateTime = None


class BoardEvent(WireModel):
    event_id: str
    session_id: str
    sequence: int
    type: str
    element_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: UTCDateTime
    board_revision: int = 0
    depends_on: list[str] = Field(default_factory=list)
    source: str = "qwen_tool"
    animate: bool = True


class BoardSnapshotEnvelope(WireModel):
    session_id: str
    revision: int
    last_sequence: int
    snapshot: BoardDocument | None = None
    snapshot_at: OptUTCDateTime = None
    board_events: list[BoardEvent] = Field(default_factory=list)


class BoardEventsResponse(WireModel):
    events: list[BoardEvent] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# transcript / notes
# ---------------------------------------------------------------------------


class TranscriptEntry(WireModel):
    id: str
    session_id: str
    sequence: int
    speaker: Literal["tutor", "student", "system"]
    text: str
    started_at: UTCDateTime
    ended_at: OptUTCDateTime = None
    attachments: list[dict] = Field(default_factory=list, exclude_if=lambda value: not value)


class TranscriptResponse(WireModel):
    entries: list[TranscriptEntry] = Field(default_factory=list)


class NoteSection(WireModel):
    heading: str
    body: str
    latex: str | None = None


class NoteSummary(WireModel):
    id: str
    lesson_id: str | None = None
    title: str
    subject: str | None = None
    status: Literal["pending", "ready", "failed"]
    created_at: UTCDateTime
    updated_at: UTCDateTime
    word_count: int = 0


class NoteDetail(NoteSummary):
    content_markdown: str | None = None
    sections: list[NoteSection] = Field(default_factory=list)
    source_transcript_id: str | None = None
    generated_by: str | None = None
    error: str | None = None


class CreateNoteRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    content_markdown: str | None = Field(default=None, max_length=100000)
    subject: str | None = Field(default=None, max_length=120)
    lesson_id: str | None = Field(default=None, max_length=36)


class GenerateNoteRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    topic: str | None = Field(default=None, max_length=2000)
    subject: str | None = Field(default=None, max_length=120)
    learning_level: str | None = Field(default=None, max_length=40)


class UpdateNoteRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=500)
    content_markdown: str | None = Field(default=None, max_length=100000)
    subject: str | None = Field(default=None, max_length=120)


class LessonNotesResponse(WireModel):
    notes: list[NoteSummary] = Field(default_factory=list)


class NotesListResponse(WireModel):
    items: list[NoteSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


class GenerateNotesRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    consent: bool = False

    @field_validator("consent", mode="before")
    @classmethod
    def _consent_must_be_bool(cls, value: Any) -> Any:
        if isinstance(value, str):
            raise ValueError("consent must be a boolean true, not a string")
        return value


class GenerateNotesResponse(WireModel):
    note: NoteDetail
    status: Literal["pending", "ready", "failed"]


class ResumeResponse(WireModel):
    lesson: LessonDetail
    board: BoardSnapshotEnvelope
    transcript_cursor: int
    needs_notes_prompt: bool


# ---------------------------------------------------------------------------
# rooms
# ---------------------------------------------------------------------------

ROOM_MEMBER_CAPACITIES = (2, 5, 10, 15, 20, 30)
ROOM_DURATIONS_MINUTES = (15, 30, 45, 60, 90, 120)


class CreateRoomRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    topic: str = Field(min_length=2, max_length=500)
    subject_category: str = Field(min_length=1, max_length=64)
    learning_level: str = Field(default="high_school", min_length=1, max_length=32)
    teaching_methodology: str = Field(min_length=1, max_length=64)
    lesson_objective: str = Field(min_length=1, max_length=32)
    objective_mode: str | None = Field(default=None, max_length=32)
    teaching_mode: Literal["solution_only", "detailed"] = "detailed"
    learning_description: str | None = Field(default=None, max_length=8000)
    member_capacity: Literal[2, 5, 10, 15, 20, 30, 40] = 5
    duration_minutes: Literal[15, 30, 45, 60, 90, 120] = 30
    scheduled_start_at: OptUTCDateTime = None
    access_mode: Literal["invite_only", "link"] = "invite_only"
    # AI-generated lesson setup config (optional; stored for teaching context).
    lesson_config: dict[str, Any] | None = None

    @field_validator("topic")
    @classmethod
    def _trim_topic(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("topic must be at least 2 characters")
        return value

    @field_validator("subject_category", "teaching_methodology", "lesson_objective")
    @classmethod
    def _trim_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("learning_description")
    @classmethod
    def _trim_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("objective_mode")
    @classmethod
    def _trim_objective_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @model_validator(mode="after")
    def _validate_schedule_and_objective(self) -> "CreateRoomRequest":
        if self.lesson_objective == "solve_question" and not self.objective_mode:
            raise ValueError("objective_mode is required for solve_question")
        if self.scheduled_start_at is not None:
            start = self.scheduled_start_at
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            if start <= datetime.now(timezone.utc):
                raise ValueError("scheduled_start_at must be in the future")
            self.scheduled_start_at = start.astimezone(timezone.utc)
        return self


class RoomSummary(WireModel):
    id: str
    host_student_id: str = ""
    role: str | None = None
    topic: str
    subject_category: str | None = None
    learning_level: str
    teaching_methodology: str | None = None
    lesson_objective: str | None = None
    objective_mode: str | None = None
    teaching_mode: str
    learning_description: str | None = None
    member_capacity: int
    duration_minutes: int
    scheduled_start_at: OptUTCDateTime = None
    access_mode: str
    room_code: str
    status: str
    lesson_id: str | None = None
    started_at: OptUTCDateTime = None
    ended_at: OptUTCDateTime = None
    participant_count: int = 0
    created_at: UTCDateTime
    updated_at: UTCDateTime


class RoomDetail(RoomSummary):
    pass


class RoomListResponse(WireModel):
    scheduled: list[RoomSummary] = Field(default_factory=list)
    recent: list[RoomSummary] = Field(default_factory=list)


class JoinRoomRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    room_code: str = Field(min_length=4, max_length=32)

    @field_validator("room_code")
    @classmethod
    def _trim_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not value:
            raise ValueError("room_code is required")
        return value


class RoomMemberSummary(WireModel):
    student_id: str
    role: str
    status: str
    display_name: str | None = None
    joined_at: UTCDateTime
    last_seen_at: OptUTCDateTime = None
    left_at: OptUTCDateTime = None


class RoomMembersResponse(WireModel):
    room_id: str
    members: list[RoomMemberSummary] = Field(default_factory=list)
    participant_count: int = 0


class RoomJoinResponse(WireModel):
    room: RoomDetail
    role: str
    lesson_id: str | None = None


class RoomStartResponse(WireModel):
    room: RoomDetail
    lesson_id: str
    lesson: LessonDetail


# ---------------------------------------------------------------------------
# Bachs subscription (MingBai Unlimited)
# ---------------------------------------------------------------------------


class SubscriptionOverview(WireModel):
    # none | trialing | active | past_due | unpaid | canceled | paused
    status: str = "none"
    entitled: bool = False
    price_usd: str = "29.00"
    price_usd_cents: int = 2900
    period_minutes_limit: int = 900
    period_seconds_limit: int = 54000
    period_seconds_used: int = 0
    period_minutes_remaining: int = 0
    current_period_start: OptUTCDateTime = None
    current_period_end: OptUTCDateTime = None
    next_billed_at: OptUTCDateTime = None
    cancel_at_period_end: bool = False
    payments_enabled: bool
    configured: bool


class SubscriptionCheckoutResponse(WireModel):
    checkout_id: str | None = None
    checkout_url: str
    reference: str




# ---------------------------------------------------------------------------
# internal (non-wire) payloads
# ---------------------------------------------------------------------------


class LessonCreationResult(WireModel):
    lesson: LessonDetail
    plan: LessonPlan

