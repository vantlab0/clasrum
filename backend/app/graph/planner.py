"""Deterministic lesson planning: topic + level + duration + memory -> plan.

The tutor must work with **no LLM and no network**: the realtime model only
narrates and draws, while the pedagogy skeleton (concepts, objectives, timing,
assessment checkpoints) is generated here, deterministically, from the
lesson request and the student's retrieved long-term memory.

Plan shape (see ``app.graph.state``):

* ``objectives``            3-5 lesson-level learning objectives
* ``concepts``              3-6 concepts with stable ids, titles, objectives,
                            ``order`` and ``status`` (contract §5 LessonPlan DTO)
* ``timing_budget``         additive metadata: warm-up / per-concept / wrap-up
* ``assessment_checkpoints`` additive metadata: one check per concept

Stable concept ids (e.g. ``c1_intuition``) make resume and idempotent planning
safe: regenerating a plan for the same lesson yields identical ids, so a
replayed ``lesson_next_concept`` cannot corrupt the teaching state.

No secrets, no I/O, no network: this module is pure and unit-testable offline.
"""
from __future__ import annotations

import math
import re
from typing import Any

from app.graph.state import (
    AssessmentCheckpoint,
    LessonPlan,
    PlanConcept,
    StudentMemory,
    TimingBudget,
    clamp,
)
from app.db.constants import ConceptStatus

# ---------------------------------------------------------------------------
# Pedagogical cycle (single source of truth shared with the prompt builders).
#
# This is guidance for the realtime lecturer, NOT a second lesson engine: it
# derives which stages deserve emphasis from the existing plan and teaching
# state. The LangGraph state machine, actions and DB schema are untouched.
# ---------------------------------------------------------------------------

STAGE_CONNECT = "connect"
STAGE_DISCOVER = "discover"
STAGE_BUILD_INTUITION = "build_intuition"
STAGE_INTRODUCE_CONCEPT = "introduce_concept"
STAGE_EXPLAIN_PROGRESSIVELY = "explain_progressively"
STAGE_DEMONSTRATE = "demonstrate"
STAGE_GUIDED_PRACTICE = "guided_practice"
STAGE_INDEPENDENT_PRACTICE = "independent_practice"
STAGE_REINFORCE = "reinforce"

#: The nine teaching moves, in their natural pedagogical order.
TEACHING_STAGES: tuple[str, ...] = (
    STAGE_CONNECT,
    STAGE_DISCOVER,
    STAGE_BUILD_INTUITION,
    STAGE_INTRODUCE_CONCEPT,
    STAGE_EXPLAIN_PROGRESSIVELY,
    STAGE_DEMONSTRATE,
    STAGE_GUIDED_PRACTICE,
    STAGE_INDEPENDENT_PRACTICE,
    STAGE_REINFORCE,
)

#: Difficulty of the deterministic plan's concept kinds.
_CONCEPT_DIFFICULTY: dict[str, str] = {
    "warmup": "simple",
    "intuition": "simple",
    "definition": "moderate",
    "core": "challenging",
    "example": "moderate",
    "practice": "challenging",
    "pitfalls": "challenging",
    "extend": "challenging",
}

_KNOWLEDGE_STRONG = "strong"
_KNOWLEDGE_DEVELOPING = "developing"
_KNOWLEDGE_WEAK = "weak"
_KNOWLEDGE_UNKNOWN = "unknown"
KNOWLEDGE_LEVELS = (_KNOWLEDGE_UNKNOWN, _KNOWLEDGE_WEAK, _KNOWLEDGE_DEVELOPING, _KNOWLEDGE_STRONG)

_TIME_BRIEF = "brief"
_TIME_NORMAL = "normal"
_TIME_GENEROUS = "generous"
TIME_BANDS = (_TIME_BRIEF, _TIME_NORMAL, _TIME_GENEROUS)

# ---------------------------------------------------------------------------
# subject inference
# ---------------------------------------------------------------------------

SUBJECTS = (
    "Mathematics",
    "Physics",
    "Chemistry",
    "Biology",
    "Computer Science",
    "English",
    "General Studies",
)

_SUBJECT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Mathematics": (
        "math", "maths", "mathematics", "algebra", "equation", "calculus", "derivative",
        "differentiat", "integral", "integrat", "function", "geometry", "trigonometr",
        "sine", "cosine", "tangent", "probability", "statistic", "matrix", "matrices",
        "vector", "polynomial", "fraction", "decimal", "percent", "ratio", "quadratic",
        "linear", "slope", "gradient", "graph", "plot", "limit", "logarithm", "log ",
        "sequence", "series", "pythagor", "triangle", "area", "volume", "circle",
        "angle", "number", "arithmetic", "prime", "factor", "set theory", "inequality",
        "parabola", "exponential", "asymptote", "permutation", "combination",
    ),
    "Physics": (
        "physics", "force", "motion", "velocity", "speed", "acceleration", "newton",
        "energy", "momentum", "gravity", "gravitation", "electric", "circuit", "wave",
        "optics", "light", "thermodynamic", "heat", "friction", "mass", "current",
        "voltage", "resistance", "magnet", "pressure", "work done", "power", "kinematic",
        "projectile", "pendulum", "lens", "mirror", "refraction", "relativity",
    ),
    "Chemistry": (
        "chemistry", "atom", "molecule", "reaction", "acid", "base", "mole", "molar",
        "bond", "periodic", "organic", "stoichiometr", "enthalpy", "solution", "oxidation",
        "reduction", "electron", "ion", "compound", "chemical", "ph ", "titration",
        "equilibrium", "hydrocarbon", "polymer", "isotope", "valency", "catalyst",
    ),
    "Biology": (
        "biology", "cell", "dna", "rna", "photosynthesis", "respiration", "evolution",
        "genetic", "enzyme", "protein", "ecosystem", "blood", "organ", "neuron", "nerve",
        "mitosis", "meiosis", "bacteria", "virus", "plant", "animal", "human body",
        "digestive", "immune", "hormone", "biology", "species", "habitat", "chromosome",
    ),
    "Computer Science": (
        "programming", "python", "javascript", "java", "code", "coding", "algorithm",
        "recursion", "recursive", "loop", "array", "list", "dictionary", "data structure",
        "complexity", "big o", "sorting", "searching", "database", "sql", "api", "class",
        "object oriented", "variable", "binary", "network", "machine learning", "neural",
        "artificial intelligence", "computer", "software", "function call", "debug",
        "compiler", "operating system", "pointer", "stack", "queue", "hash", "tree", "graph theory",
    ),
    "English": (
        "english", "grammar", "essay", "literature", "poem", "poetry", "novel", "writing",
        "comprehension", "punctuation", "tense", "vocabulary", "shakespeare", "narrative",
        "paragraph", "summary writing", "letter writing",
    ),
}


def infer_subject(topic: str, declared: str | None = None) -> str:
    """Infer a canonical subject from explicit metadata or topic keywords.

    An explicit ``declared`` subject wins when it normalises to a known subject;
    otherwise keyword frequency decides; unknown topics fall back to
    ``General Studies`` so planning always succeeds.
    """
    if declared:
        cleaned = str(declared).strip()
        for subject in SUBJECTS:
            if cleaned.lower() == subject.lower():
                return subject
        for alias, subject in (
            ("math", "Mathematics"),
            ("physics", "Physics"),
            ("chem", "Chemistry"),
            ("bio", "Biology"),
            ("computer", "Computer Science"),
            ("programming", "Computer Science"),
            ("cs", "Computer Science"),
            ("english", "English"),
        ):
            if cleaned.lower().startswith(alias):
                return subject
    text = f" {str(topic or '').lower()} "
    scores: dict[str, int] = {}
    for subject, keywords in _SUBJECT_KEYWORDS.items():
        score = 0
        for keyword in keywords:
            if keyword in text:
                score += 2 if len(keyword) >= 6 else 1
        if score:
            scores[subject] = score
    if not scores:
        return "General Studies"
    return max(scores.items(), key=lambda item: (item[1], item[0]))[0]


# ---------------------------------------------------------------------------
# concept arc
# ---------------------------------------------------------------------------

#: kind -> (title template, objective templates)
_ARC: dict[str, tuple[str, ...]] = {
    "warmup": (
        "Warm-up: revisiting {focus}",
        "Recall the prerequisite ideas behind {focus}",
        "Rebuild confidence with a short, familiar example",
    ),
    "intuition": (
        "Intuition behind {topic}",
        "Explain {topic} in everyday language before using symbols",
        "Describe one real situation where {topic} appears",
    ),
    "definition": (
        "Defining {topic} precisely",
        "State the formal definition of {topic}",
        "Identify the quantities and notation involved",
    ),
    "core": (
        "The core idea of {topic}",
        "Derive or justify the central rule of {topic}",
        "Apply the rule to a simple case and predict the result",
    ),
    "example": (
        "Worked example: {topic}",
        "Walk through a fully worked example step by step",
        "Justify each step using the definition from the previous concept",
    ),
    "practice": (
        "Practice: {topic}",
        "Solve one guided and one independent problem on {topic}",
        "Check the answer with a second method or an estimate",
    ),
    "pitfalls": (
        "Common mistakes with {topic}",
        "Recognise the most frequent errors and why they happen",
        "Correct a deliberately flawed solution",
    ),
    "extend": (
        "Extending {topic}",
        "Connect {topic} to a related idea or a harder variant",
        "Sketch when the standard approach stops working",
    ),
}

_SUBJECT_ARC: dict[str, tuple[str, ...]] = {
    "Mathematics": ("intuition", "definition", "core", "example", "practice", "pitfalls"),
    "Physics": ("intuition", "definition", "core", "example", "practice", "pitfalls"),
    "Chemistry": ("intuition", "definition", "core", "example", "practice", "pitfalls"),
    "Biology": ("intuition", "definition", "core", "example", "practice", "extend"),
    "Computer Science": ("intuition", "definition", "core", "example", "practice", "pitfalls"),
    "English": ("intuition", "definition", "example", "practice", "pitfalls", "extend"),
    "General Studies": ("intuition", "definition", "core", "example", "practice", "extend"),
}

_SUBJECT_VERBS: dict[str, tuple[str, ...]] = {
    "Mathematics": ("calculate", "justify algebraically", "estimate before computing"),
    "Physics": ("model the situation", "reason with units and vectors", "predict then verify"),
    "Chemistry": ("balance and count particles", "reason about structure and energy", "predict products"),
    "Biology": ("trace the process step by step", "relate structure to function", "compare systems"),
    "Computer Science": ("trace the execution mentally", "reason about invariants", "test edge cases"),
    "English": ("read closely", "argue with evidence from the text", "draft and revise"),
    "General Studies": ("explain clearly", "use an example", "connect to prior knowledge"),
}

_ASSESSMENT_TEMPLATES: dict[str, str] = {
    "warmup": "Quick recall: what do you already remember about {focus}?",
    "intuition": "In your own words, what does {topic} describe? Can you give one everyday example?",
    "definition": "State the definition of {topic} and name the key quantities in it.",
    "core": "Explain why the core rule of {topic} works, not just what it is.",
    "example": "Walk me through how you would solve a similar {topic} problem step by step.",
    "practice": "Try this independently: apply {topic} to a new problem and explain your reasoning.",
    "pitfalls": "Spot the mistake: what is the most common error with {topic}, and how do you avoid it?",
    "extend": "How would you extend {topic} to a harder case? What changes?",
}

_CONCEPT_COUNT_BY_DURATION = ((10, 3), (20, 4), (35, 5), (10_000, 6))


def concept_count_for(duration_minutes: int) -> int:
    minutes = max(1, int(duration_minutes or 20))
    for limit, count in _CONCEPT_COUNT_BY_DURATION:
        if minutes <= limit:
            return count
    return 6


def _slugify(text: str, *, fallback: str = "topic") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    return (slug or fallback)[:48]


def _level_phrasing(learning_level: str) -> str:
    level = str(learning_level or "").strip().lower()
    if level in {"middle_school", "middle-school", "middle", "ks3", "beginner"}:
        return "Use simple language, concrete examples and short sentences."
    if level in {"high_school", "high-school", "high", "secondary", "ks4", "intermediate"}:
        return "Assume secondary-school background; keep notation standard and clean."
    if level in {"undergraduate", "university", "college", "advanced", "expert"}:
        return "Assume exam-level maturity; move quickly through basics and emphasise rigour."
    return "Match the student's demonstrated level; check understanding often."


def _distribute_minutes(
    total_minutes: int, concept_count: int, *, warmup: bool
) -> tuple[TimingBudget, int]:
    total = max(5, int(total_minutes))
    warmup_minutes = max(1, round(total * 0.12)) if warmup else max(1, round(total * 0.08))
    wrapup_minutes = max(1, round(total * 0.10))
    remaining = max(concept_count, total - warmup_minutes - wrapup_minutes)
    base = remaining // concept_count
    per_concept = [base] * concept_count
    for index in range(remaining - base * concept_count):
        per_concept[index % concept_count] += 1
    budget = TimingBudget(
        total_minutes=total,
        warmup_minutes=warmup_minutes,
        per_concept_minutes=[int(value) for value in per_concept],
        wrapup_minutes=wrapup_minutes,
    )
    return budget, per_concept[0] if per_concept else 5


def _memory_focus(memory: StudentMemory | dict[str, Any] | None, subject: str) -> str | None:
    """Never seed a fresh lesson with prior memory.

    The signature is kept for callers, but every lesson plan is generated from
    its own topic/subject/level only. Long-term mastery or difficulty from an
    earlier topic must not introduce a warmup concept into a new lesson.
    """
    return None


def generate_plan(
    *,
    topic: str,
    subject: str | None,
    learning_level: str,
    duration_minutes: int,
    student_memory: StudentMemory | dict[str, Any] | None = None,
) -> LessonPlan:
    """Generate a deterministic, memory-aware lesson plan (3-6 concepts)."""
    topic = str(topic or "").strip() or "Today's topic"
    resolved_subject = infer_subject(topic, subject)
    duration = max(1, int(duration_minutes or 20))
    count = concept_count_for(duration)
    arc = list(_SUBJECT_ARC.get(resolved_subject, _SUBJECT_ARC["General Studies"]))
    verbs = _SUBJECT_VERBS.get(resolved_subject, _SUBJECT_VERBS["General Studies"])

    focus = _memory_focus(student_memory, resolved_subject)
    has_warmup = focus is not None and duration >= 10
    if has_warmup:
        arc = ["warmup"] + arc[: max(1, count - 1)]
    else:
        arc = arc[:count]
    concept_count = len(arc)

    budget, _ = _distribute_minutes(duration, concept_count, warmup=has_warmup)
    per_concept = budget.get("per_concept_minutes") or [5] * concept_count

    concepts: list[PlanConcept] = []
    checkpoints: list[AssessmentCheckpoint] = []
    for index, kind in enumerate(arc):
        template = _ARC[kind]
        title_template = template[0]
        title = title_template.format(topic=topic, focus=focus or topic)
        objective_templates = template[1:]
        objectives = [
            objective.format(topic=topic, focus=focus or topic, verb=verbs[index % len(verbs)])
            for objective in objective_templates
        ][:2]
        objectives.append(
            f"Check understanding by having the student {verbs[index % len(verbs)]}."
        )
        concept: PlanConcept = PlanConcept(
            id=f"c{index + 1}_{kind}",
            title=title,
            order=index + 1,
            status=ConceptStatus.PENDING,
            # One concise teaching description for the classroom checkpoint;
            # the full generated plan (kept in the DB row) is never sent to Qwen.
            description=objectives[0] if objectives else "",
            objectives=objectives,
            estimated_minutes=int(per_concept[index]) if index < len(per_concept) else 5,
        )
        concepts.append(concept)
        checkpoints.append(
            AssessmentCheckpoint(
                concept_id=concept["id"],
                prompt=_ASSESSMENT_TEMPLATES.get(kind, "Explain {topic} in your own words.").format(
                    topic=topic, focus=focus or topic
                ),
            )
        )

    lesson_objectives = [
        f"Explain {topic} in your own words, with one example.",
        f"Apply the main rule or process of {topic} independently.",
        f"Recognise and correct common mistakes in {topic}.",
    ]
    if has_warmup and focus:
        lesson_objectives.insert(0, f"Rebuild fluency on prerequisite: {focus}.")

    concept_ids = [c["id"] for c in concepts]

    # Prerequisites: warmup focus when memory shows a gap, else foundational phrasing.
    prerequisites: list[str] = []
    if focus:
        prerequisites.append(f"Recall the prerequisite: {focus}.")
    prerequisites.append(f"Basic familiarity with {resolved_subject}.")
    prerequisites.append(f"Willingness to attempt a problem on {topic} before seeing the answer.")

    teaching_stages = [
        {"name": "hook", "description": f"Activate prior knowledge and set the goal for {topic}.", "order": 1, "concept_ids": concept_ids[:1]},
        {"name": "build", "description": "Introduce each concept one small step at a time with examples.", "order": 2, "concept_ids": concept_ids},
        {"name": "check", "description": "Verify understanding with questions before moving on.", "order": 3, "concept_ids": concept_ids},
        {"name": "practice", "description": "Guided then independent exercises.", "order": 4, "concept_ids": concept_ids},
        {"name": "wrap_up", "description": "Recap key takeaways; address remaining misconceptions.", "order": 5, "concept_ids": concept_ids[-1:]},
        {"name": "final_assessment", "description": "Final assessment against completion criteria.", "order": 6, "concept_ids": concept_ids},
    ]

    examples: list[dict[str, Any]] = []
    exercises: list[dict[str, Any]] = []
    understanding_checks: list[dict[str, Any]] = []
    for concept in concepts:
        cid = concept["id"]
        examples.append({
            "concept_id": cid,
            "title": f"Worked example: {concept['title']}",
            "kind": "worked_example",
            "content": f"A concrete example that shows {concept['title']} in action on {topic}.",
        })
        exercises.append({
            "id": f"ex_{cid}",
            "concept_id": cid,
            "kind": "practice",
            "prompt": f"Apply {concept['title']} to a fresh example.",
            "solution": "See the worked example; justify each step.",
        })
        understanding_checks.append({
            "id": f"check_{cid}",
            "concept_id": cid,
            "question": f"Explain {concept['title']} in your own words with one example.",
            "expected_answer": f"Accurate restatement of {concept['title']} plus a correct example.",
        })

    final_assessment = {
        "description": f"End-of-lesson check covering all concepts of {topic}.",
        "questions": [
            {"id": f"final_{cid}", "concept_id": cid, "question": cp["prompt"], "expected_answer": cp.get("expected_answer")}
            for cid, cp in zip(concept_ids, checkpoints)
        ],
        "passing_criteria": [
            "Demonstrate every learning objective.",
            "Resolve previously noted misconceptions.",
        ],
    }

    completion_criteria = [
        "Student can restate each concept accurately in their own words.",
        "Student completes guided and independent exercises.",
        "Student passes the final assessment against each learning objective.",
        "Open misconceptions are corrected.",
    ]

    return LessonPlan(
        objectives=lesson_objectives,
        prerequisites=prerequisites,
        teaching_stages=teaching_stages,
        concepts=concepts,
        examples=examples,
        understanding_checks=understanding_checks,
        exercises=exercises,
        final_assessment=final_assessment,
        completion_criteria=completion_criteria,
        timing_budget=budget,
        assessment_checkpoints=checkpoints,
        generated_by="deterministic",
        topic=topic,
        subject=resolved_subject,
    )


def plan_objectives_from_concepts(plan: LessonPlan | dict[str, Any]) -> list[str]:
    """Flatten concept objectives for prompts (bounded)."""
    objectives: list[str] = []
    for concept in (plan or {}).get("concepts", []):
        for objective in concept.get("objectives") or []:
            text = str(objective).strip()
            if text and text not in objectives:
                objectives.append(text)
    return objectives[:12]


def first_actionable_concept(plan: LessonPlan | dict[str, Any]) -> PlanConcept | None:
    """First concept that is not completed, in plan order."""
    concepts = list((plan or {}).get("concepts", []))
    concepts.sort(key=lambda concept: int(concept.get("order") or 0))
    for concept in concepts:
        if concept.get("status") != ConceptStatus.COMPLETED:
            return concept
    return concepts[0] if concepts else None


def plan_is_usable(plan: LessonPlan | dict[str, Any] | None) -> bool:
    """A plan is usable when it has at least one concept with an id and title."""
    if not isinstance(plan, dict):
        return False
    concepts = plan.get("concepts") or []
    return any(isinstance(concept, dict) and concept.get("id") and concept.get("title") for concept in concepts)


# ---------------------------------------------------------------------------
# Adaptive pedagogy derivation (pure; no new state keys or actions).
# ---------------------------------------------------------------------------


def concept_kind(concept: dict[str, Any] | None) -> str:
    """Recover the deterministic arc kind from a concept's id or title."""
    if not isinstance(concept, dict):
        return "core"
    concept_id = str(concept.get("id") or "")
    if "_" in concept_id:
        candidate = concept_id.rsplit("_", 1)[-1]
        if candidate in _CONCEPT_DIFFICULTY:
            return candidate
    title = str(concept.get("title") or "").lower()
    # Legacy concepts may only have a human title. Look for the arc kind as a
    # whole word anywhere in it ("Worked example: fractions" -> example).
    words = re.findall(r"[a-z]+", title)
    for kind in sorted(_CONCEPT_DIFFICULTY, key=len, reverse=True):
        if kind in words:
            return kind
    return ""


def concept_difficulty(concept: dict[str, Any] | None) -> str:
    """simple | moderate | challenging, from the existing plan concept."""
    return _CONCEPT_DIFFICULTY.get(concept_kind(concept), "moderate")


#: Which of the seven depth dimensions matter most for each plan concept kind.
_DEPTH_BY_KIND: dict[str, tuple[str, ...]] = {
    "warmup": ("meaning", "links to prior concepts"),
    "intuition": ("meaning", "why it matters", "everyday example"),
    "definition": ("meaning", "notation", "common misunderstandings"),
    "core": ("how it works", "why it works", "links to prior concepts"),
    "example": ("how to demonstrate it", "where it is applied"),
    "practice": ("where it is applied", "how to demonstrate it"),
    "pitfalls": ("common misunderstandings", "how to demonstrate it"),
    "extend": ("links to other concepts", "where it is applied"),
}


def depth_focus_for(concept: dict[str, Any] | None) -> tuple[str, ...]:
    """Depth dimensions worth emphasising for this concept (never all forced)."""
    return _DEPTH_BY_KIND.get(concept_kind(concept), ("how it works", "where it is applied"))


def knowledge_level_from(
    state: dict[str, Any] | None = None,
    memory: dict[str, Any] | None = None,
) -> str:
    """Infer lesson-local knowledge from evidence already in teaching state.

    Never reads student-wide history. With no evidence the level is
    ``unknown`` so the tutor DISCOVERs before assuming anything.
    """
    state = state if isinstance(state, dict) else {}
    memory = memory if isinstance(memory, dict) else {}
    results = [item for item in (state.get("assessment_results") or []) if isinstance(item, dict)]
    observations = [
        str(item.get("observation") or "")
        for item in (memory.get("observations") or [])
        if isinstance(item, dict)
    ]
    if not results and not observations:
        return _KNOWLEDGE_UNKNOWN

    score = clamp(state.get("understanding_score") or 0.0)
    recent = results[-3:]
    correct = sum(1 for item in recent if bool(item.get("correct")))
    weak_words = ("struggl", "confus", "does not understand", "didn't understand", "mistake", "not sure")
    if any(word in text.lower() for text in observations for word in weak_words):
        return _KNOWLEDGE_WEAK
    if score >= 0.75 or (len(recent) >= 2 and correct == len(recent)):
        return _KNOWLEDGE_STRONG
    if score <= 0.34 or (recent and not bool(recent[-1].get("correct")) and correct == 0):
        return _KNOWLEDGE_WEAK
    return _KNOWLEDGE_DEVELOPING


def time_band_for(remaining_minutes: int | None, concept: dict[str, Any] | None = None) -> str:
    """brief | normal | generous, from remaining time or concept estimate."""
    if remaining_minutes is not None:
        minutes = int(remaining_minutes)
    elif isinstance(concept, dict):
        try:
            minutes = int(concept.get("estimated_minutes") or 5)
        except (TypeError, ValueError):
            minutes = 5
    else:
        minutes = 5
    if minutes <= 5:
        return _TIME_BRIEF
    if minutes <= 25:
        return _TIME_NORMAL
    return _TIME_GENEROUS


def stages_for_concept(
    concept: dict[str, Any] | None,
    *,
    knowledge: str = _KNOWLEDGE_UNKNOWN,
    time: str = _TIME_NORMAL,
    is_first: bool = False,
) -> tuple[str, ...]:
    """Which cycle stages deserve emphasis for this concept.

    Adaptive by design: simple ideas and short lessons skip stages; difficult
    ideas and weak/uncertain knowledge receive the full teaching path. The
    returned stages are guidance for speech, not a state-machine transition.
    """
    if knowledge not in KNOWLEDGE_LEVELS:
        knowledge = _KNOWLEDGE_UNKNOWN
    if time not in TIME_BANDS:
        time = _TIME_NORMAL
    difficulty = concept_difficulty(concept)
    known_basics = knowledge == _KNOWLEDGE_STRONG

    stages: list[str] = []
    # CONNECT / DISCOVER belong at the start, or whenever evidence is missing.
    if knowledge in {_KNOWLEDGE_UNKNOWN, _KNOWLEDGE_WEAK} or (
        is_first and knowledge != _KNOWLEDGE_STRONG
    ):
        stages.append(STAGE_CONNECT)
        stages.append(STAGE_DISCOVER)
    if difficulty == "challenging" or not known_basics:
        stages.append(STAGE_BUILD_INTUITION)
    stages.append(STAGE_INTRODUCE_CONCEPT)
    if difficulty != "simple" or not known_basics:
        stages.append(STAGE_EXPLAIN_PROGRESSIVELY)
    if difficulty in {"moderate", "challenging"} or knowledge == _KNOWLEDGE_WEAK:
        stages.append(STAGE_DEMONSTRATE)
    if difficulty in {"moderate", "challenging"} and time != _TIME_BRIEF and not known_basics:
        stages.append(STAGE_GUIDED_PRACTICE)
    if (
        difficulty == "challenging" and time != _TIME_BRIEF
    ) or (difficulty == "moderate" and time == _TIME_GENEROUS):
        stages.append(STAGE_INDEPENDENT_PRACTICE)
    stages.append(STAGE_REINFORCE)
    return tuple(stage for stage in TEACHING_STAGES if stage in stages)


def level_phrasing(learning_level: str) -> str:
    """Public, pure phrasing hint for a configured learning level."""
    return _level_phrasing(learning_level)


def pedagogy_for_lesson(
    *,
    plan: dict[str, Any] | None = None,
    teaching_state: dict[str, Any] | None = None,
    student_memory: dict[str, Any] | None = None,
    remaining_minutes: int | None = None,
) -> dict[str, Any]:
    """Derive teaching emphasis from the *existing* plan + state (pure)."""
    plan = plan if isinstance(plan, dict) else {}
    teaching_state = teaching_state if isinstance(teaching_state, dict) else {}
    concepts = [item for item in (plan.get("concepts") or []) if isinstance(item, dict)]
    current_id = teaching_state.get("current_concept") or teaching_state.get("current_concept_id")
    concept = next((item for item in concepts if item.get("id") == current_id), None)
    if concept is None:
        concept = next(
            (item for item in concepts if item.get("status") == ConceptStatus.IN_PROGRESS), None
        )
    if concept is None:
        concept = first_actionable_concept(plan)

    knowledge = knowledge_level_from(teaching_state, student_memory)
    band = time_band_for(remaining_minutes, concept)
    first = bool(concepts) and (
        current_id is None or str(current_id) == str(concepts[0].get("id"))
    )
    results = [item for item in (teaching_state.get("assessment_results") or []) if isinstance(item, dict)]
    latest = results[-1] if results else {}
    needs_revisit = (
        str(teaching_state.get("recommended_action") or "") in {"reteach_concept", "review"}
        or bool(latest) and latest.get("correct") is False
    )
    return {
        "concept": dict(concept) if isinstance(concept, dict) else None,
        "difficulty": concept_difficulty(concept),
        "knowledge": knowledge,
        "time": band,
        "stages": list(stages_for_concept(concept, knowledge=knowledge, time=band, is_first=first)),
        "depth_focus": list(depth_focus_for(concept)),
        "needs_revisit": bool(needs_revisit),
    }


__all__ = [
    "KNOWLEDGE_LEVELS",
    "STAGE_BUILD_INTUITION",
    "STAGE_CONNECT",
    "STAGE_DEMONSTRATE",
    "STAGE_DISCOVER",
    "STAGE_EXPLAIN_PROGRESSIVELY",
    "STAGE_GUIDED_PRACTICE",
    "STAGE_INDEPENDENT_PRACTICE",
    "STAGE_INTRODUCE_CONCEPT",
    "STAGE_REINFORCE",
    "SUBJECTS",
    "TEACHING_STAGES",
    "TIME_BANDS",
    "concept_count_for",
    "concept_difficulty",
    "concept_kind",
    "depth_focus_for",
    "first_actionable_concept",
    "generate_plan",
    "infer_subject",
    "knowledge_level_from",
    "level_phrasing",
    "pedagogy_for_lesson",
    "plan_is_usable",
    "plan_objectives_from_concepts",
    "stages_for_concept",
    "time_band_for",
]
