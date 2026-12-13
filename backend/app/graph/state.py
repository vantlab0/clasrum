"""``LessonState`` — the LangGraph teaching-state contract.

Authority: ``docs/CONTRACTS.md`` §9. The state is a JSON-safe ``TypedDict``; the
LangGraph checkpoint (``thread_id == lesson_id``) is the authoritative store,
while ``lesson_checkpoints.state`` in the relational DB is only a resume index
(read-back fallback when checkpoints are unavailable, e.g. in-memory mode).

Everything in this module is pure: helpers mutate copies and clamp values so a
corrupt/legacy state can never produce an out-of-range DTO.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, TypedDict
try:
    from typing_extensions import NotRequired  # type: ignore[assignment]
except ImportError:  # pragma: no cover - Python < 3.11
    from typing import NotRequired  # type: ignore[assignment]

from app.db.constants import ConceptStatus, LessonStatus

MASTERY_MIN = 0
MASTERY_MAX = 5
MAX_ASSESSMENT_RESULTS = 200

# Conversation modes (persisted conversation metadata; server-authoritative).
CONVERSATION_MODE_GENERAL_CHAT = "general_chat"
CONVERSATION_MODE_TOPIC_LEARNING = "topic_learning"
CONVERSATION_MODES = frozenset(
    {CONVERSATION_MODE_GENERAL_CHAT, CONVERSATION_MODE_TOPIC_LEARNING}
)
DEFAULT_CONVERSATION_MODE = CONVERSATION_MODE_GENERAL_CHAT

# Mastery status vocabulary shared with app.graph.memory.
STATUS_NOT_STARTED = "not_started"
STATUS_LEARNING = "learning"
STATUS_NEEDS_PRACTICE = "needs_practice"
STATUS_MASTERED = "mastered"
MASTERY_STATUSES = frozenset(
    {STATUS_NOT_STARTED, STATUS_LEARNING, STATUS_NEEDS_PRACTICE, STATUS_MASTERED}
)


class PlanConcept(TypedDict, total=False):
    """One teaching checkpoint of a lesson plan (also in ``lesson_plans``).

    The classroom checkpoint is deliberately small: a stable id, a short
    title, its order/status, and at most one concise teaching description.
    Legacy ``objectives``/enrichment keys are accepted on read but are not
    retained in the normalized (LangGraph checkpoint) plan — see
    :func:`_normalize_plan`. The relational ``lesson_plans`` row keeps the
    full generated plan for REST/MinGPT compatibility.
    """

    id: str
    title: str
    order: int
    status: str  # pending | in_progress | completed
    description: NotRequired[str]  # one concise teaching description
    objectives: list[str]
    estimated_minutes: NotRequired[int]
    # Optional per-concept enrichment (legacy read-compat only).
    examples: NotRequired[list[dict[str, Any]]]
    understanding_checks: NotRequired[list[dict[str, Any]]]
    exercises: NotRequired[list[dict[str, Any]]]


class TimingBudget(TypedDict, total=False):
    total_minutes: int
    warmup_minutes: int
    per_concept_minutes: list[int]
    wrapup_minutes: int


class AssessmentCheckpoint(TypedDict, total=False):
    concept_id: str
    prompt: str
    expected_answer: NotRequired[str]


class TeachingStage(TypedDict, total=False):
    """One teaching stage in the lesson (e.g. hook, build, check, wrap-up)."""

    name: str
    description: str
    order: int
    concept_ids: list[str]


class FinalAssessment(TypedDict, total=False):
    """End-of-lesson assessment: questions + how completion is judged."""

    description: str
    questions: list[dict[str, Any]]
    passing_criteria: list[str]


class LessonPlan(TypedDict, total=False):
    """LessonPlan DTO payload (contract §5) plus additive planning metadata.

    Required by the MiniGPT topic-learning contract (persisted before
    teaching starts): learning objectives, prerequisites, teaching stages,
    concepts, examples, understanding checks, exercises, final assessment and
    completion criteria.
    """

    objectives: list[str]               # learning objectives
    prerequisites: list[str]            # what a student should already know
    teaching_stages: list[TeachingStage]
    concepts: list[PlanConcept]
    examples: list[dict[str, Any]]      # worked examples (per or cross concept)
    understanding_checks: list[dict[str, Any]]
    exercises: list[dict[str, Any]]
    final_assessment: FinalAssessment
    completion_criteria: list[str]
    timing_budget: TimingBudget
    assessment_checkpoints: list[AssessmentCheckpoint]
    generated_by: str
    topic: str
    subject: str


class AssessmentResult(TypedDict, total=False):
    """One evaluated answer kept in state for progress/mastery calculation."""

    question_id: str | None
    concept: str
    question: str
    expected_answer: str | None
    student_answer: str
    correct: bool
    verdict: str  # correct | partially_correct | incorrect (final verdicts only)
    feedback: str | None
    mastery_delta: int
    at: str


class ClassworkItem(TypedDict, total=False):
    """One tracked classwork question (voice-submitted in realtime lessons)."""

    id: str
    prompt: str
    kind: str  # calculation | multiple_choice | short_answer | working_steps | explanation
    expected_answer: str | None
    question_id: str | None  # LessonAssessment row id
    status: str  # pending | in_progress | evaluated
    student_answer: str | None
    verdict: str | None  # correct | partially_correct | incorrect
    correct: bool | None
    feedback: str | None


class ClassworkSet(TypedDict, total=False):
    """Active classwork assignment kept in checkpoint state.

    Survives reconnects (checkpoint-authoritative). Completion requires an
    explicit advance past the last evaluated item — silence alone never
    completes classwork.
    """

    id: str
    title: str
    instructions: str
    concept: str | None
    items: list[ClassworkItem]
    current_index: int
    status: str  # active | completed


class StudentMemory(TypedDict, total=False):
    """Compact lesson-local memory snapshot (see app.graph.memory).

    Cross-lesson topics, profile history and global mastery are never loaded.
    """

    profile: dict[str, Any]
    mastery: list[dict[str, Any]]
    observations: list[dict[str, Any]]
    prior_difficulty: list[str]
    subjects_studied: list[str]
    lesson_history: list[dict[str, Any]]


class LessonState(TypedDict, total=False):
    """The teaching state (contract §9, verbatim keys)."""

    lesson_id: str
    student_id: str
    topic: str
    subject: str
    learning_level: str
    duration_minutes: int
    plan: LessonPlan
    current_concept: str | None
    completed_concepts: list[str]
    pending_concepts: list[str]
    understanding_score: float
    assessment_results: list[AssessmentResult]
    weak_areas: list[str]
    classwork: ClassworkSet | None
    student_memory: StudentMemory
    board_revision: int
    board_snapshot_ref: str | None
    elapsed_seconds: int
    remaining_seconds: int
    status: str
    recommended_action: str | None
    last_updated: str
    conversation_mode: str  # general_chat | topic_learning (persisted, server-set)


def now_iso() -> str:
    """RFC 3339 UTC with milliseconds (contract §1)."""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return low
    if numeric != numeric or numeric in (float("inf"), float("-inf")):
        return low
    return max(low, min(high, numeric))


def clamp_mastery(value: int) -> int:
    try:
        numeric = int(value)
    except (TypeError, ValueError):
        return MASTERY_MIN
    return max(MASTERY_MIN, min(MASTERY_MAX, numeric))


def new_lesson_state(
    *,
    lesson_id: str,
    student_id: str,
    topic: str,
    subject: str,
    learning_level: str,
    duration_minutes: int,
    conversation_mode: str = "general_chat",
) -> LessonState:
    """Build a fresh, fully-populated state for a brand new lesson."""
    minutes = max(1, min(int(duration_minutes or 20), 240))
    return LessonState(
        lesson_id=str(lesson_id),
        student_id=str(student_id),
        topic=str(topic),
        subject=str(subject or ""),
        learning_level=str(learning_level or "high_school"),
        duration_minutes=minutes,
        plan=LessonPlan(objectives=[], concepts=[], generated_by="deterministic"),
        current_concept=None,
        completed_concepts=[],
        pending_concepts=[],
        understanding_score=0.0,
        assessment_results=[],
        weak_areas=[],
        classwork=None,
        student_memory=StudentMemory(),
        board_revision=0,
        board_snapshot_ref=None,
        elapsed_seconds=0,
        remaining_seconds=minutes * 60,
        status=LessonStatus.CREATED,
        recommended_action=None,
        last_updated=now_iso(),
        conversation_mode=normalize_conversation_mode(conversation_mode),
    )


def state_from_lesson(lesson: Any) -> LessonState:
    """Build a minimal state from a ``Lesson`` ORM row (pre-graph bootstrap)."""
    mode = getattr(lesson, "mode", "general_chat") or "general_chat"
    return new_lesson_state(
        lesson_id=lesson.id,
        student_id=lesson.student_id,
        topic=lesson.topic,
        subject=lesson.subject or "",
        learning_level=lesson.learning_level,
        duration_minutes=lesson.duration_minutes,
        conversation_mode=mode,
    )


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _known_strings(value: Any) -> list[str]:
    return [str(item) for item in _as_list(value) if isinstance(item, (str, int))]


def normalize_conversation_mode(value: Any) -> str:
    """Coerce a persisted conversation_mode to a known value (never trust input)."""
    mode = str(value or "").strip().lower()
    return mode if mode in CONVERSATION_MODES else DEFAULT_CONVERSATION_MODE


def _normalize_classwork(raw: Any) -> ClassworkSet | None:
    data = _as_dict(raw)
    if not data:
        return None
    items: list[ClassworkItem] = []
    for index, item in enumerate(_as_list(data.get("items"))[:20]):
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "pending")
        if status not in {"pending", "in_progress", "evaluated"}:
            status = "pending"
        items.append(
            ClassworkItem(
                id=str(item.get("id") or f"cw{index + 1}"),
                prompt=str(item.get("prompt") or "")[:1000],
                kind=str(item.get("kind") or "short_answer")[:40],
                expected_answer=(str(item["expected_answer"])[:1000] if item.get("expected_answer") else None),
                question_id=(str(item["question_id"]) if item.get("question_id") else None),
                status=status,
                student_answer=(str(item["student_answer"])[:2000] if item.get("student_answer") else None),
                verdict=(str(item["verdict"]) if item.get("verdict") else None),
                correct=(bool(item["correct"]) if isinstance(item.get("correct"), bool) else None),
                feedback=(str(item["feedback"])[:1000] if item.get("feedback") else None),
            )
        )
    if not items:
        return None
    status = str(data.get("status") or "active")
    if status not in {"active", "completed"}:
        status = "active"
    try:
        current_index = max(0, min(int(data.get("current_index") or 0), len(items) - 1))
    except (TypeError, ValueError):
        current_index = 0
    return ClassworkSet(
        id=str(data.get("id") or "classwork"),
        title=str(data.get("title") or "Classwork")[:240],
        instructions=str(data.get("instructions") or "")[:1000],
        concept=(str(data["concept"])[:240] if data.get("concept") else None),
        items=items,
        current_index=current_index,
        status=status,
    )


def normalize_state(raw: Any) -> LessonState:
    """Coerce an arbitrary persisted value into a valid :class:`LessonState`."""
    data = _as_dict(raw)
    duration = data.get("duration_minutes", 20)
    try:
        duration_minutes = max(1, min(int(duration), 240))
    except (TypeError, ValueError):
        duration_minutes = 20

    status = str(data.get("status") or LessonStatus.CREATED)
    if status not in LessonStatus.ALL:
        status = LessonStatus.CREATED

    plan_raw = _as_dict(data.get("plan"))
    plan = _normalize_plan(plan_raw)
    completed = _known_strings(data.get("completed_concepts"))
    pending = _known_strings(data.get("pending_concepts"))
    known_concept_ids = [concept.get("id") for concept in plan.get("concepts", []) if concept.get("id")]
    completed = [item for item in completed if item in set(known_concept_ids)]
    pending = [item for item in pending if item in set(known_concept_ids)]
    current = data.get("current_concept")
    current = str(current) if current else None
    if current is not None and current not in set(known_concept_ids):
        current = None

    assessment_results: list[AssessmentResult] = []
    for item in _as_list(data.get("assessment_results"))[-MAX_ASSESSMENT_RESULTS:]:
        if isinstance(item, dict):
            assessment_results.append(dict(item))

    try:
        elapsed = max(0, int(data.get("elapsed_seconds") or 0))
    except (TypeError, ValueError):
        elapsed = 0
    try:
        remaining = max(0, int(data.get("remaining_seconds", duration_minutes * 60)))
    except (TypeError, ValueError):
        remaining = duration_minutes * 60
    try:
        board_revision = max(0, int(data.get("board_revision") or 0))
    except (TypeError, ValueError):
        board_revision = 0

    snapshot_ref = data.get("board_snapshot_ref")
    recommended = data.get("recommended_action")

    return LessonState(
        lesson_id=str(data.get("lesson_id") or ""),
        student_id=str(data.get("student_id") or ""),
        topic=str(data.get("topic") or ""),
        subject=str(data.get("subject") or ""),
        learning_level=str(data.get("learning_level") or "high_school"),
        duration_minutes=duration_minutes,
        plan=plan,
        current_concept=current,
        completed_concepts=completed,
        pending_concepts=pending,
        understanding_score=clamp(data.get("understanding_score") or 0.0),
        assessment_results=assessment_results,
        weak_areas=list(dict.fromkeys(_known_strings(data.get("weak_areas"))))[:20],
        classwork=_normalize_classwork(data.get("classwork")),
        student_memory=StudentMemory(**_as_dict(data.get("student_memory"))),
        board_revision=board_revision,
        board_snapshot_ref=str(snapshot_ref) if snapshot_ref else None,
        elapsed_seconds=elapsed,
        remaining_seconds=remaining,
        status=status,
        recommended_action=str(recommended) if recommended else None,
        last_updated=str(data.get("last_updated") or now_iso()),
        conversation_mode=normalize_conversation_mode(data.get("conversation_mode")),
    )


def _short_text(value: Any, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _normalize_plan(raw: dict[str, Any]) -> LessonPlan:
    """Normalize a plan to the minimal classroom checkpoint sequence.

    Only the ordered checkpoints (id/title/order/status plus one concise
    description, derived from the first legacy objective when no explicit
    description exists), the topic/subject, and generation metadata are
    retained in LangGraph checkpoint state. Long objectives, assessment
    checkpoint collections, teaching-stage trees, example/exercise/
    understanding-check libraries and final-assessment documents are NOT
    retained here; the full generated plan remains in the relational
    ``lesson_plans`` row for REST/MinGPT reads (see graph ``_upsert_plan_row``
    merge).
    """
    concepts: list[PlanConcept] = []
    for index, item in enumerate(_as_list(raw.get("concepts"))):
        if not isinstance(item, dict):
            continue
        concept_id = str(item.get("id") or f"concept_{index + 1}")
        status = str(item.get("status") or ConceptStatus.PENDING)
        if status not in {ConceptStatus.PENDING, ConceptStatus.IN_PROGRESS, ConceptStatus.COMPLETED}:
            status = ConceptStatus.PENDING
        objectives = _known_strings(item.get("objectives"))
        description = _short_text(item.get("description") or (objectives[0] if objectives else ""))
        concept: PlanConcept = PlanConcept(
            id=concept_id,
            title=_short_text(item.get("title") or concept_id, 240),
            order=int(item.get("order") or index + 1),
            status=status,
            objectives=[description] if description and objectives else objectives[:1],
        )
        if description:
            concept["description"] = description
        estimated = item.get("estimated_minutes")
        if isinstance(estimated, int):
            concept["estimated_minutes"] = estimated
        concepts.append(concept)
    concepts.sort(key=lambda c: int(c.get("order") or 0))
    plan = LessonPlan(
        objectives=_known_strings(raw.get("objectives"))[:1],
        concepts=concepts,
        generated_by=str(raw.get("generated_by") or "deterministic"),
    )
    timing = _as_dict(raw.get("timing_budget"))
    if timing:
        plan["timing_budget"] = TimingBudget(**timing)  # type: ignore[typeddict-item]
    if raw.get("topic"):
        plan["topic"] = str(raw["topic"])
    if raw.get("subject"):
        plan["subject"] = str(raw["subject"])
    return plan


# ---------------------------------------------------------------------------
# derived views
# ---------------------------------------------------------------------------


def concept_by_id(plan: LessonPlan | dict[str, Any], concept_id: str | None) -> PlanConcept | None:
    if not concept_id:
        return None
    for concept in (plan or {}).get("concepts", []):
        if concept.get("id") == concept_id:
            return concept
    return None


def concept_by_title_or_id(
    plan: LessonPlan | dict[str, Any], needle: str | None
) -> PlanConcept | None:
    if not needle:
        return None
    needle = str(needle).strip()
    for concept in (plan or {}).get("concepts", []):
        if needle in {concept.get("id"), concept.get("title")}:
            return concept
    lowered = needle.lower()
    for concept in (plan or {}).get("concepts", []):
        title = str(concept.get("title") or "").lower()
        if title and (lowered in title or title in lowered):
            return concept
    return None


def compute_progress(state: LessonState) -> float:
    concepts = (state.get("plan") or {}).get("concepts") or []
    if not concepts:
        return 0.0
    completed = set(state.get("completed_concepts") or [])
    done = sum(1 for concept in concepts if concept.get("id") in completed)
    return round(clamp(done / len(concepts)), 4)


def derive_recommended_action(state: LessonState) -> str:
    if state.get("status") == LessonStatus.COMPLETED:
        return "lesson_complete"
    current = state.get("current_concept")
    if not current:
        return "lesson_complete" if not state.get("pending_concepts") else "review"
    latest = (state.get("assessment_results") or [])[-1] if state.get("assessment_results") else None
    if latest and latest.get("correct") is False:
        return "reteach_concept"
    if latest and latest.get("correct") is True:
        return "advance_concept"
    return "teach_concept"


def status_for_mastery(mastery_level: int) -> str:
    """Map a 0..5 mastery level to the contract status vocabulary."""
    level = clamp_mastery(mastery_level)
    if level <= 0:
        return STATUS_NOT_STARTED
    if level >= MASTERY_MAX:
        return STATUS_MASTERED
    if level <= 2:
        return STATUS_NEEDS_PRACTICE
    return STATUS_LEARNING


def teaching_state(state: LessonState) -> dict[str, Any]:
    """TeachingState DTO (contract §5) derived from the graph state."""
    plan = state.get("plan") or {}
    current = concept_by_id(plan, state.get("current_concept"))
    concepts = plan.get("concepts") or []
    return {
        "current_concept_id": state.get("current_concept"),
        "current_concept_title": (current or {}).get("title"),
        "completed_concept_ids": list(state.get("completed_concepts") or []),
        "pending_concept_ids": list(state.get("pending_concepts") or []),
        "progress": compute_progress(state),
        "understanding_score": round(clamp(state.get("understanding_score") or 0.0), 4),
        "assessment_results": list(state.get("assessment_results") or []),
        "weak_areas": list(state.get("weak_areas") or []),
        "classwork": state.get("classwork"),
        "recommended_action": state.get("recommended_action")
        or derive_recommended_action(state),
        "is_finished": state.get("status") == LessonStatus.COMPLETED
        or (bool(concepts) and compute_progress(state) >= 1.0),
        "remaining_seconds": int(state.get("remaining_seconds") or 0),
        "elapsed_seconds": int(state.get("elapsed_seconds") or 0),
        "status": state.get("status") or LessonStatus.CREATED,
    }


def minimal_checkpoints(plan: LessonPlan | dict[str, Any] | None) -> list[dict[str, Any]]:
    """Ordered, minimal teaching checkpoints: id, title and one short description."""
    concepts = list((plan or {}).get("concepts") or []) if isinstance(plan, dict) else []
    ordered = [c for c in concepts if isinstance(c, dict)]
    ordered.sort(key=lambda c: int(c.get("order") or 0))
    result: list[dict[str, Any]] = []
    for index, concept in enumerate(ordered):
        cid = str(concept.get("id") or f"checkpoint_{index + 1}")
        objectives = concept.get("objectives") or []
        description = _short_text(
            concept.get("description") or (objectives[0] if objectives else ""), 200
        )
        item: dict[str, Any] = {
            "id": cid,
            "title": _short_text(concept.get("title") or cid, 240),
        }
        if description:
            item["description"] = description
        result.append(item)
    return result


def _current_classwork_item(state: LessonState | dict[str, Any]) -> dict[str, Any] | None:
    """Only the active classwork item (never the whole set) for Qwen context."""
    classwork = state.get("classwork") if isinstance(state, dict) else None
    if not isinstance(classwork, dict) or classwork.get("status") != "active":
        return None
    items = [i for i in (classwork.get("items") or []) if isinstance(i, dict)]
    try:
        index = max(0, min(int(classwork.get("current_index") or 0), len(items) - 1)) if items else 0
    except (TypeError, ValueError):
        index = 0
    current = items[index] if items else {}
    return {
        "id": str(classwork.get("id") or "classwork"),
        "title": _short_text(classwork.get("title") or "Classwork", 120),
        "current_index": index,
        "total_items": len(items),
        "current_item": {
            "id": str(current.get("id") or ""),
            "prompt": _short_text(current.get("prompt") or "", 400),
            "kind": str(current.get("kind") or "short_answer"),
            "status": str(current.get("status") or "pending"),
        },
    }


def classroom_checkpoint_state(
    state: LessonState | dict[str, Any] | None,
    *,
    pending_question: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ONLY lesson state the active classroom (Qwen) pipeline may use.

    Topic, ordered checkpoints, current/completed/remaining checkpoint ids
    and lesson status — plus the current pending question or active
    classwork item only when one genuinely exists. No student memory, no
    understanding scores, no assessment history, no transcripts/summaries.
    """
    data = dict(state or {})
    plan = data.get("plan") or {}
    # ``load_lesson_state`` payloads nest the DTO; accept both shapes.
    teaching = data.get("teaching_state") if isinstance(data.get("teaching_state"), dict) else {}
    checkpoints = minimal_checkpoints(plan)
    known_ids = [c["id"] for c in checkpoints]
    completed = [
        str(cid)
        for cid in (data.get("completed_concepts") or teaching.get("completed_concept_ids") or [])
        if str(cid) in set(known_ids)
    ]
    current = data.get("current_concept") or teaching.get("current_concept_id")
    current = str(current) if current and str(current) in set(known_ids) else None
    if current is None:
        current = next((cid for cid in known_ids if cid not in set(completed)), None)
    remaining = [cid for cid in known_ids if cid not in set(completed)]
    result: dict[str, Any] = {
        "topic": str(data.get("topic") or ""),
        "checkpoints": checkpoints,
        "current_checkpoint_id": current,
        "current_concept_id": current,
        "completed_checkpoint_ids": completed,
        "completed_concept_ids": list(completed),
        "remaining_checkpoint_ids": remaining,
        "pending_concept_ids": list(remaining),
        "status": str(data.get("status") or teaching.get("status") or LessonStatus.CREATED),
    }
    if pending_question and pending_question.get("question"):
        result["pending_question"] = {
            "question_id": pending_question.get("question_id"),
            "question": _short_text(pending_question.get("question"), 500),
            "concept": pending_question.get("concept"),
        }
    classwork = _current_classwork_item(data if data.get("classwork") else teaching)
    if classwork is not None:
        result["classwork"] = classwork
    return result


def compact_tool_result(
    state: LessonState | dict[str, Any] | None,
    *,
    tool_name: str = "",
    args: dict[str, Any] | None = None,
    pending_question: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compact tool result for Qwen: next action only, never full state.

    Checkpoint tools return success + current/next checkpoint + finished.
    Question/classwork tools return only the current interaction. No
    assessment history, understanding scores, weak areas or student memory.
    """
    checkpoint = classroom_checkpoint_state(state or {}, pending_question=pending_question)
    checkpoints = checkpoint["checkpoints"]
    title_by_id = {c["id"]: c["title"] for c in checkpoints}
    current_id = checkpoint["current_checkpoint_id"]
    # Next checkpoint = first remaining checkpoint after the current one.
    remaining = checkpoint["remaining_checkpoint_ids"]
    next_id: str | None = None
    if current_id and current_id in remaining:
        idx = remaining.index(current_id)
        next_id = remaining[idx + 1] if idx + 1 < len(remaining) else None
    elif remaining:
        next_id = remaining[0]
    is_finished = bool(
        checkpoint["status"] == LessonStatus.COMPLETED
        or (checkpoints and not remaining)
    )
    result: dict[str, Any] = {
        "ok": True,
        "tool": tool_name or None,
        "current_checkpoint_id": current_id,
        "current_concept_id": current_id,
        "current_checkpoint_title": title_by_id.get(current_id or ""),
        "next_checkpoint_id": next_id,
        "next_concept_id": next_id,
        "next_checkpoint_title": title_by_id.get(next_id or "") if next_id else None,
        "completed_checkpoint_ids": checkpoint["completed_checkpoint_ids"],
        "is_finished": is_finished,
        "finished": is_finished,
        "status": checkpoint["status"],
    }
    result = {k: v for k, v in result.items() if v is not None}
    if checkpoint.get("pending_question"):
        result["pending_question"] = checkpoint["pending_question"]
    args = args or {}
    if tool_name in {"lesson_check_answer", "lesson_submit_classwork"}:
        latest: dict[str, Any] | None = None
        for item in reversed((state or {}).get("assessment_results") or []):
            if isinstance(item, dict) and str(item.get("student_answer") or "") == str(args.get("student_answer") or ""):
                latest = item
                break
        if latest is None:
            results = [i for i in ((state or {}).get("assessment_results") or []) if isinstance(i, dict)]
            latest = results[-1] if results and tool_name == "lesson_check_answer" else None
        if latest is not None:
            result["verdict"] = latest.get("verdict")
            result["correct"] = latest.get("correct")
            if latest.get("feedback"):
                result["feedback"] = _short_text(latest.get("feedback"), 300)
        else:
            if args.get("verdict"):
                result["verdict"] = args.get("verdict")
            if isinstance(args.get("correct"), bool):
                result["correct"] = args.get("correct")
            if args.get("feedback"):
                result["feedback"] = _short_text(args.get("feedback"), 300)
    if checkpoint.get("classwork"):
        result["classwork"] = checkpoint["classwork"]
    return result


__all__ = [
    "AssessmentCheckpoint",
    "FinalAssessment",
    "TeachingStage",
    "CONVERSATION_MODES",
    "CONVERSATION_MODE_GENERAL_CHAT",
    "CONVERSATION_MODE_TOPIC_LEARNING",
    "DEFAULT_CONVERSATION_MODE",
    "normalize_conversation_mode",
    "AssessmentResult",
    "ConceptStatus",
    "LessonPlan",
    "LessonState",
    "MASTERY_MAX",
    "MASTERY_MIN",
    "MASTERY_STATUSES",
    "minimal_checkpoints",
    "PlanConcept",
    "STATUS_LEARNING",
    "STATUS_MASTERED",
    "STATUS_NEEDS_PRACTICE",
    "STATUS_NOT_STARTED",
    "StudentMemory",
    "TimingBudget",
    "clamp",
    "clamp_mastery",
    "classroom_checkpoint_state",
    "compact_tool_result",
    "compute_progress",
    "concept_by_id",
    "concept_by_title_or_id",
    "derive_recommended_action",
    "new_lesson_state",
    "normalize_state",
    "now_iso",
    "state_from_lesson",
    "status_for_mastery",
    "teaching_state",
]
