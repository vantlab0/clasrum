"""Quiz-specific generation — distinct from the flashcard prompt.

The "test yourself" feature asks for multiple-choice questions with one
correct answer and three plausible distractors. It deliberately does NOT reuse
the flashcard generator, whose prompt asks for front/back recall cards.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import Settings
from app.contracts import dtos
from app.flashcards.context import FlashcardContext
from app.notes.board_context import element_text

MAX_QUESTIONS = 20
MAX_QUESTION_CHARS = 300
MAX_ANSWER_CHARS = 300


class QuizGenerationError(RuntimeError):
    """Raised when quiz questions cannot be generated or validated."""


_QUIZ_SYSTEM_PROMPT = (
    "You are an assessment designer for secondary-school students. Create "
    "exactly {count} MULTIPLE-CHOICE quiz questions about the topic and lesson "
    "material below. Each question must have: \"question\" (a clear stem), "
    "\"correct_answer\" (one unambiguous correct answer), \"distractors\" (an "
    "array of exactly THREE plausible but incorrect short answers that target "
    "common misconceptions), and \"explanation\" (one short sentence explaining "
    "why the correct answer is right). Never invent facts not grounded in the "
    "material. Use age-appropriate language for ages 12-18. Return STRICT JSON "
    "only - no markdown, no commentary, no code fences - as one object with a "
    "single key \"questions\" mapping to an array of question objects."
)

_QUIZ_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["questions"],
    "properties": {
        "questions": {
            "type": "array",
            "maxItems": MAX_QUESTIONS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["question", "correct_answer", "distractors"],
                "properties": {
                    "question": {"type": "string"},
                    "correct_answer": {"type": "string"},
                    "distractors": {
                        "type": "array",
                        "minItems": 3,
                        "maxItems": 3,
                        "items": {"type": "string"},
                    },
                    "explanation": {"type": ["string", "null"]},
                },
            },
        }
    },
}


def _clean(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _build_user_prompt(context: FlashcardContext, *, topic: str,
                       subject: str | None, class_level: str | None,
                       question_count: int) -> str:
    objectives = "\n".join(
        f"- {objective}" for objective in (context.plan.objectives or [])
    )
    concepts = "\n".join(
        f"- {concept.title}" for concept in (context.plan.concepts or []) if concept.title
    )
    board = "\n".join(
        f"[{element.get('element_id')}] ({element.get('type')}) {element_text(element)}"
        for element in context.board_elements
    )
    transcript = "\n".join(
        f"[{entry.get('speaker')}] {entry.get('text')}"
        for entry in context.transcript
        if isinstance(entry, dict) and entry.get("text")
    )
    description = str(getattr(context.lesson, "learning_description", None) or "").strip()[:2000]
    return (
        f"Create {question_count} multiple-choice quiz questions about: {topic}\n"
        f"Subject: {subject or 'unspecified'}\n"
        f"Level: {class_level or 'unspecified'}\n"
        f"Assessment brief: {description or '(none)'}\n\n"
        f"Learning objectives:\n{objectives or '(none)'}\n\n"
        f"Concepts:\n{concepts or '(none)'}\n\n"
        f"Board content:\n{board or '(empty board)'}\n\n"
        f"Transcript:\n{transcript or '(no transcript)'}\n\n"
        "Return JSON only, no markdown fences."
    )


def _normalise(payload: Any, question_count: int) -> list[dict[str, Any]]:
    raw = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise QuizGenerationError("quiz model did not return a questions array")
    questions: list[dict[str, Any]] = []
    for item in raw[: min(question_count, MAX_QUESTIONS)]:
        if not isinstance(item, dict):
            continue
        stem = _clean(item.get("question"), MAX_QUESTION_CHARS)
        correct = _clean(item.get("correct_answer"), MAX_ANSWER_CHARS)
        if not stem or not correct:
            continue
        raw_distractors = item.get("distractors")
        distractors: list[str] = []
        if isinstance(raw_distractors, list):
            for value in raw_distractors[:3]:
                text = _clean(value, MAX_ANSWER_CHARS)
                if text and text.lower() != correct.lower() and text not in distractors:
                    distractors.append(text)
        while len(distractors) < 3:
            distractors.append(f"Another idea related to {stem[:40]}")
        explanation = item.get("explanation")
        questions.append(
            {
                "question": stem,
                "correct_answer": correct,
                "distractors": distractors[:3],
                "explanation": _clean(explanation, 500) or None,
            }
        )
    if not questions:
        raise QuizGenerationError("quiz model returned no usable questions")
    return questions


def generate_offline(context: FlashcardContext, *, topic: str,
                     subject: str | None, class_level: str | None,
                     question_count: int) -> list[dict[str, Any]]:
    """Deterministic quiz fallback grounded in the lesson plan/board."""
    concepts = [c.title for c in (context.plan.concepts or []) if c.title]
    if not concepts:
        for element in context.board_elements[:10]:
            text = element_text(element)
            if text:
                concepts.append(text[:80])
    if not concepts:
        concepts = [topic]
    questions: list[dict[str, Any]] = []
    for index in range(min(question_count, MAX_QUESTIONS)):
        concept = concepts[index % len(concepts)]
        questions.append(
            {
                "question": f"Which statement best describes {concept}?",
                "correct_answer": f"{concept} is explained by the lesson material on {topic}.",
                "distractors": [
                    f"{concept} is unrelated to {topic}.",
                    f"{concept} only applies outside this lesson.",
                    f"{concept} has no clear definition.",
                ],
                "explanation": f"Recall the lesson's explanation of {concept}.",
            }
        )
    return questions


async def generate_with_llm(context: FlashcardContext, settings: Settings, *,
                            topic: str, subject: str | None,
                            class_level: str | None,
                            question_count: int) -> list[dict[str, Any]]:
    key = settings.effective_notes_api_key
    if not key:
        raise QuizGenerationError("no quiz API key configured")
    url = settings.notes_base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": settings.notes_model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": _QUIZ_SYSTEM_PROMPT.format(count=question_count)},
            {
                "role": "user",
                "content": _build_user_prompt(
                    context, topic=topic, subject=subject,
                    class_level=class_level, question_count=question_count,
                ),
            },
        ],
        "response_format": {"type": "json_object"},
        "json_schema": _QUIZ_JSON_SCHEMA,
    }
    try:
        async with httpx.AsyncClient(timeout=settings.notes_timeout_seconds) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=body,
            )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        text = content if isinstance(content, str) else json.dumps(content)
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise QuizGenerationError("quiz model did not return a JSON object")
        payload = json.loads(text[start : end + 1])
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise QuizGenerationError(f"quiz model request failed: {exc}") from exc
    return _normalise(payload, question_count)


async def generate(context: FlashcardContext, settings: Settings, *, topic: str,
                   subject: str | None, class_level: str | None,
                   question_count: int) -> list[dict[str, Any]]:
    if settings.effective_notes_api_key:
        return await generate_with_llm(
            context, settings, topic=topic, subject=subject,
            class_level=class_level, question_count=question_count,
        )
    return generate_offline(
        context, topic=topic, subject=subject,
        class_level=class_level, question_count=question_count,
    )


__all__ = [
    "QuizGenerationError",
    "generate",
    "generate_offline",
    "generate_with_llm",
    "_QUIZ_SYSTEM_PROMPT",
]
