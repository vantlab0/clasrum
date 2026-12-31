"""Generate a structured lesson-setup suggestion with Qwen 3.7 Flash.

The model recommends a configuration; it does NOT execute the lesson and it
must NOT invent registry IDs. Registry mapping is validated server-side.
"""
from __future__ import annotations

import logging
from typing import Any

from app.config import Settings
from app.providers.errors import ProviderBadOutput, ProviderError
from app.providers.qwen_flash import ModelRequest, QwenFlashProvider, extract_json_object
from app.teaching_profiles import registry

logger = logging.getLogger(__name__)

MAX_TOPIC = 500
MAX_DESC = 4000

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "subject_category": {"type": "string"},
        "subject": {"type": "string"},
        "domain": {"type": "string"},
        "category": {"type": "string"},
        "subcategory": {"type": "string"},
        "topic": {"type": "string"},
        "learning_focus": {"type": "string"},
        "teaching_methodology": {"type": "string"},
        "teaching_approach": {"type": "string"},
        "lesson_objective": {"type": "string"},
        "objective_mode": {"type": ["string", "null"]},
        "academic_level": {"type": ["string", "null"]},
        "reasoning": {"type": "string"},
    },
    "required": [
        "subject_category", "subject", "domain", "category", "subcategory",
        "topic", "learning_focus", "teaching_methodology", "teaching_approach",
        "lesson_objective", "objective_mode", "academic_level", "reasoning",
    ],
}


def _registry_guide() -> str:
    lines: list[str] = []
    for subject in registry.SUBJECTS:
        methods = ", ".join(f"{m.code} ({m.name})" for m in subject.methodologies)
        lines.append(f"- {subject.code} / {subject.name}: methods [{methods}]")
    objectives = []
    for code, value in registry.OBJECTIVES.items():
        modes = ", ".join(m["code"] for m in value.get("modes", [])) or "none"
        objectives.append(f"- {code}: modes [{modes}]")
    return "Subjects and valid methodology codes:\n" + "\n".join(lines) + "\nObjectives:\n" + "\n".join(objectives)


def _fallback(topic: str) -> dict[str, Any]:
    clean = (topic or "").strip()[:MAX_TOPIC] or "General topic"
    return {
        "subject_category": registry.DEFAULT_SUBJECT,
        "subject": "Mathematics",
        "domain": "General",
        "category": "General",
        "subcategory": "General",
        "topic": clean,
        "learning_focus": f"Understand the key ideas behind: {clean}",
        "teaching_methodology": registry.DEFAULT_METHODOLOGY,
        "teaching_approach": "Explain the topic clearly, build from basics, use examples, and check understanding.",
        "lesson_objective": "learn_topic",
        "objective_mode": None,
        "academic_level": None,
        "reasoning": "Fallback configuration used because AI suggestion was unavailable.",
        "source": "fallback",
    }


def _clean_text(value: Any, *, max_len: int = 160, default: str = "") -> str:
    if not isinstance(value, str):
        return default
    text = " ".join(value.strip().split())
    if not text:
        return default
    return text[:max_len].strip()


def _best_subject(subject_category: str, subject: str, domain: str, topic: str) -> tuple[str, str]:
    # 1) exact code
    code = (subject_category or "").strip().lower()
    if code in registry.SUBJECTS_BY_CODE:
        return code, registry.SUBJECTS_BY_CODE[code].name
    # 2) exact/known name
    name_lower = (subject or "").strip().lower()
    for s in registry.SUBJECTS:
        if s.name.lower() == name_lower or s.code == name_lower:
            return s.code, s.name
    # 3) keyword heuristic on all text
    hay = " ".join([subject_category, subject, domain, topic]).lower()
    keyword_map = [
        ("mathematics", ["math", "algebra", "calculus", "geometry", "trig", "statistic", "probab", "equation", "fraction", "derivative", "integral", "matrix", "vector"]),
        ("physics_engineering", ["physics", "engineering", "mechanic", "thermo", "electric", "magnet", "optic", "quantum", "nuclear", "force", "energy", "circuit"]),
        ("biology", ["biology", "anatomy", "cell", "gene", "ecology", "organ", "physiology", "evolution", "microbio"]),
        ("chemistry", ["chemistry", "molecule", "reaction", "organic", "stoichi", "acid", "base", "periodic", "chemical"]),
        ("computer_science", ["computer", "program", "coding", "algorithm", "data structure", "software", "database", "network", "cyber", "ai", "machine learning", "python", "javascript"]),
        ("history", ["history", "war", "civilization", "empire", "revolution", "ancient", "medieval", "century"]),
        ("geography", ["geography", "map", "climate", "continent", "river", "mountain", "population", "urban"]),
        ("economics", ["economics", "economy", "inflation", "market", "supply", "demand", "gdp", "finance", "trade"]),
        ("accounting", ["accounting", "ledger", "debit", "credit", "balance sheet", "audit", "bookkeeping"]),
        ("literature", ["literature", "poem", "novel", "essay", "literary", "shakespeare", "fiction", "drama"]),
    ]
    for code, words in keyword_map:
        if any(w in hay for w in words):
            s = registry.SUBJECTS_BY_CODE[code]
            return s.code, s.name
    # No forced academic match: keep a stable fallback subject for registry resolution,
    # but the free-form subject/domain fields preserve the real meaning.
    return registry.DEFAULT_SUBJECT, _clean_text(subject, max_len=80, default="General")


def _best_methodology(subject_code: str, methodology: str, teaching_approach: str, objective: str) -> str:
    subject = registry.SUBJECTS_BY_CODE.get(subject_code) or registry.SUBJECTS_BY_CODE[registry.DEFAULT_SUBJECT]
    allowed = {m.code for m in subject.methodologies}
    code = (methodology or "").strip().lower()
    if code in allowed:
        return code
    # name match
    for m in subject.methodologies:
        if m.name.lower() == code:
            return m.code
    hay = f"{methodology} {teaching_approach} {objective}".lower()
    heuristics = {
        "step_by_step": ["step by step", "step-by-step", "worked", "solve", "calculation"],
        "conceptual": ["concept", "intuition", "understand why", "explain why"],
        "real_world": ["real world", "applied", "everyday", "practical example"],
        "proof": ["proof", "prove", "derive", "derivation", "rigor"],
        "graphical": ["graph", "visual", "plot", "diagram"],
        "problem_solving": ["problem solving", "strategy", "exam technique"],
        "numerical": ["numerical", "calculate", "compute"],
        "visual": ["visual", "demonstration", "diagram"],
        "experimental": ["experiment", "lab", "scientific method"],
        "engineering": ["engineering", "design"],
        "derivation": ["derive", "derivation"],
        "anatomy": ["anatomy", "structure", "label"],
        "processes": ["process", "cycle", "steps"],
        "classification": ["classify", "compare", "taxonomy"],
        "diagram_learning": ["diagram", "label"],
        "molecular": ["molecular", "cellular"],
        "lab": ["lab", "experiment"],
        "calculations": ["calculation", "compute", "stoichiometry"],
        "mechanisms": ["mechanism"],
        "structures": ["structure", "molecular structure"],
        "equations": ["equation", "balance"],
        "walkthrough": ["walkthrough", "code", "programming"],
        "debugging": ["debug"],
        "algorithms": ["algorithm", "data structure", "complexity"],
        "architecture": ["architecture", "system design"],
        "implementation": ["implement", "build"],
        "chronological": ["chronological", "timeline"],
        "context": ["context", "background"],
        "cause_effect": ["cause", "effect"],
        "comparative": ["compare", "comparative"],
        "sources": ["source", "primary source"],
        "maps": ["map"],
        "physical": ["physical geography"],
        "human": ["human geography"],
        "environmental": ["environment"],
        "spatial": ["spatial"],
        "theory": ["theory", "model"],
        "numerical_graphical": ["graph", "numerical"],
        "case_study": ["case study"],
        "policy": ["policy"],
        "statements": ["financial statement"],
        "transactions": ["transaction", "debit", "credit"],
        "principles": ["principle"],
        "exercises": ["exercise", "practice"],
        "textual": ["textual", "close reading"],
        "devices": ["literary device"],
        "essay": ["essay"],
    }
    for method, words in heuristics.items():
        if method in allowed and any(w in hay for w in words):
            return method
    # sensible objective-based fallback
    if objective == "solve_question" and "problem_solving" in allowed:
        return "problem_solving"
    if objective == "solve_question" and "step_by_step" in allowed:
        return "step_by_step"
    return subject.methodologies[0].code if subject.methodologies else registry.DEFAULT_METHODOLOGY


def _normalize_objective(value: Any, objective_mode: Any) -> tuple[str, str | None]:
    objective = str(value or "").strip().lower()
    aliases = {
        "learn": "learn_topic",
        "learn_topic": "learn_topic",
        "understand": "learn_topic",
        "solve": "solve_question",
        "solve_question": "solve_question",
        "question": "solve_question",
        "problem_solving": "solve_question",
        "exam": "exam_prep",
        "exam_prep": "exam_prep",
        "exam_preparation": "exam_prep",
        "prepare_for_exam": "exam_prep",
    }
    objective = aliases.get(objective, "learn_topic")
    if objective not in registry.OBJECTIVES:
        objective = "learn_topic"
    mode = str(objective_mode).strip().lower() if isinstance(objective_mode, str) and objective_mode.strip() else None
    allowed_modes = {m["code"] for m in registry.OBJECTIVES[objective]["modes"]}
    if mode not in allowed_modes:
        # heuristic from free-form mode text
        raw = str(objective_mode or "").lower()
        if objective == "solve_question":
            if "exam" in raw:
                mode = "exam"
            elif "check" in raw or "my solution" in raw:
                mode = "check"
            elif "guided" in raw:
                mode = "guided"
            elif "worked" in raw or "complete" in raw:
                mode = "worked"
            elif "understand" in raw:
                mode = "understand"
            else:
                mode = "guided"
        else:
            mode = None
    return objective, mode


def _normalize(raw: dict[str, Any], *, topic: str) -> dict[str, Any]:
    subject_category, subject_name = _best_subject(
        _clean_text(raw.get("subject_category"), max_len=64),
        _clean_text(raw.get("subject"), max_len=80),
        _clean_text(raw.get("domain"), max_len=120),
        topic,
    )
    objective, objective_mode = _normalize_objective(raw.get("lesson_objective"), raw.get("objective_mode"))
    methodology = _best_methodology(
        subject_category,
        _clean_text(raw.get("teaching_methodology"), max_len=64),
        _clean_text(raw.get("teaching_approach"), max_len=240),
        objective,
    )
    resolved = registry.resolve(subject_category, methodology)
    subject_label = _clean_text(raw.get("subject"), max_len=80, default=subject_name)
    # If resolver fell back to math but model clearly gave a non-math domain, keep labels.
    domain = _clean_text(raw.get("domain"), max_len=120, default=subject_label)
    category = _clean_text(raw.get("category"), max_len=120, default=domain)
    subcategory = _clean_text(raw.get("subcategory"), max_len=120, default=_clean_text(raw.get("topic"), max_len=120, default=topic[:120]))
    learning_focus = _clean_text(raw.get("learning_focus"), max_len=240, default=f"Understand {topic.strip()[:160]}")
    teaching_approach = _clean_text(
        raw.get("teaching_approach"), max_len=300,
        default=resolved.description,
    )
    academic_level = raw.get("academic_level")
    academic_level = _clean_text(academic_level, max_len=60) if isinstance(academic_level, str) else None
    reasoning = _clean_text(raw.get("reasoning"), max_len=300, default="Suggested based on the topic.")
    return {
        "subject_category": resolved.subject_category,
        "subject": subject_label,
        "domain": domain,
        "category": category,
        "subcategory": subcategory,
        "topic": _clean_text(raw.get("topic"), max_len=200, default=topic.strip()[:200]),
        "learning_focus": learning_focus,
        "teaching_methodology": resolved.methodology,
        "teaching_methodology_name": resolved.name,
        "teaching_approach": teaching_approach,
        "lesson_objective": objective,
        "objective_mode": objective_mode,
        "academic_level": academic_level,
        "reasoning": reasoning,
        "source": "ai",
    }


def _build_prompt(topic: str, description: str | None, learning_level: str | None) -> tuple[str, str]:
    system = (
        "You configure a 1:1 tutoring lesson. Return ONLY one JSON object matching the schema. "
        "Understand the student's topic/question and recommend the best lesson configuration. "
        "Pick the closest valid subject_category and teaching_methodology from the registry list when possible; "
        "if the request is outside those subjects, still choose the closest safe registry subject_category/methodology for execution, "
        "but set subject/domain/category/subcategory/teaching_approach to the real meaning. "
        "lesson_objective must be one of: learn_topic, solve_question, exam_prep. "
        "objective_mode is only for solve_question (understand|guided|worked|exam|check), else null. "
        "No markdown, no extra keys."
    )
    user = (
        _registry_guide()
        + "\n\nStudent request/topic:\n" + topic.strip()[:MAX_TOPIC]
        + "\nLearning level (optional):\n" + ((learning_level or "").strip()[:60] or "(not specified)")
        + "\nExtra context (optional):\n" + ((description or "").strip()[:MAX_DESC] or "(none)")
        + "\n\nReturn JSON now."
    )
    return system, user


async def generate_lesson_config(
    *,
    topic: str,
    description: str | None,
    learning_level: str | None,
    settings: Settings,
) -> dict[str, Any]:
    clean_topic = (topic or "").strip()
    if len(clean_topic) < 2:
        raise ValueError("topic must be at least 2 characters")

    # If no key configured, return a deterministic fallback (still useful).
    key = settings.effective_notes_api_key or settings.effective_qwen_flash_api_key
    if not key:
        return _fallback(clean_topic)

    system, user = _build_prompt(clean_topic, description, learning_level)
    request = ModelRequest(
        purpose="context",
        system_prompt=system,
        user_prompt=user,
        schema_name="lesson_config_suggestion",
        json_schema=_SCHEMA,
        temperature=0.2,
        max_tokens=900,
        timeout_seconds=min(float(settings.notes_timeout_seconds or 60), 60.0),
        response_mode="json",
    )

    # Prefer notes key/base_url (same as existing Qwen 3.7 Flash usage) for consistency.
    provider = QwenFlashProvider(
        settings,
        purpose="context",
        model=settings.notes_model or settings.qwen_flash_model,
        base_url=settings.notes_base_url or settings.qwen_flash_base_url,
        api_key=settings.effective_notes_api_key or settings.effective_qwen_flash_api_key,
    )
    try:
        response = await provider.complete(request)
        raw = response.content if isinstance(response.content, dict) else extract_json_object(response.raw_text)
        return _normalize(raw, topic=clean_topic)
    except (ProviderError, ProviderBadOutput, ValueError, KeyError, TypeError) as exc:
        logger.warning("lesson config generation failed; using fallback: %s", exc)
        return _fallback(clean_topic)
    except Exception as exc:  # pragma: no cover
        logger.warning("lesson config generation unexpected failure; using fallback: %s", exc)
        return _fallback(clean_topic)
