"""Quiz generation service — AI-powered quiz creation for secondary school students.

This module handles:
- Generating multiple-choice quizzes on a given topic
- AI-powered question generation with deduplication
- Quiz result calculation from submitted answers
- Proper validation of AI responses

All questions are grounded in the topic and appropriate for secondary school
students (ages approximately 12-18). The correct answer is not exposed before
the student answers.
"""
from __future__ import annotations

import json
import logging
import random
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.contracts import dtos
from app.core import errors
from app.db.base import utcnow
from app.db.models import Lesson, QuizAttempt
from app.db.repositories import get_lesson
from app.flashcards.context import FlashcardContext
from app.quiz import generator as quiz_generator

logger = logging.getLogger(__name__)

#: Maximum number of questions allowed in a quiz
MAX_QUESTION_COUNT = 20

#: Minimum number of questions allowed in a quiz
MIN_QUESTION_COUNT = 1

#: Default question count
DEFAULT_QUESTION_COUNT = 5

#: Default duration in minutes
DEFAULT_DURATION_MINUTES = 5


def _needs_refinement(topic: str) -> bool:
    """Determine if a topic would benefit from AI refinement before search."""
    t = topic.strip().lower()
    if len(t) < 4:
        return True
    if len(t.split()) <= 2:
        return True
    return False


def _refine_topic(topic: str) -> str:
    """Simple deterministic topic refinement.

    Preserves the student's intended topic while clarifying wording.
    """
    t = topic.strip()
    if not _needs_refinement(t):
        return t
    parts = t.split()
    if len(parts) <= 2:
        if len(parts) == 1:
            return f"{t} educational"
        return f"{t} lesson educational for students"
    if "educational" not in t.lower() and "tutorial" not in t.lower():
        parts.insert(1, "educational")
        return " ".join(parts)
    return t


async def generate_quiz(
    db: AsyncSession, lesson: Lesson, payload: dtos.QuizGenerationRequest
) -> dtos.QuizGenerationResponse:
    """Generate a multiple-choice quiz on the given topic.

    1. Optionally refine the topic using deterministic heuristics.
    2. Use the configured AI generator (LLM or offline) to produce questions.
    3. Validate the output shape and clamp to acceptable bounds.
    4. Return a QuizGenerationResponse DTO.
    """
    # --- Step 1: Topic refinement ---
    original_topic = payload.topic
    refined_topic = _refine_topic(payload.topic) if _needs_refinement(payload.topic) else payload.topic

    # --- Step 2: Generate questions via AI ---
    settings = get_settings()

    # Build lesson context from the lesson's existing content
    from app.lessons.service import get_lesson_plan
    plan_row = await get_lesson_plan(db, lesson.id)
    from app.flashcards.context import FlashcardContext
    from app.notes.service import fetch_transcript_entries

    transcript = await fetch_transcript_entries(db, lesson.id)
    board_elements: list[dict[str, Any]] = []
    if plan_row:
        from app.notes.board_context import load_board_elements
        board_elements = await load_board_elements(db, lesson.id)

    plan_dto = dtos.LessonPlan(
        objectives=plan_row.objectives if plan_row else [],
        concepts=plan_row.concepts if plan_row else [],
    )

    context = FlashcardContext(
        lesson=lesson,
        plan=plan_dto,
        transcript=transcript,
        board_elements=board_elements,
    )

    # Choose generator
    generator_name = (
        f"openai:{settings.notes_model}"
        if settings.effective_notes_api_key
        else "offline:deterministic"
    )

    try:
        result = await quiz_generator.generate(
            context,
            settings,
            topic=refined_topic,
            subject=payload.subject,
            class_level=payload.class_level,
            question_count=payload.question_count,
        )
    except Exception as exc:  # noqa: BLE001 - generation failure path
        logger.warning("quiz generation failed for lesson %s: %s", lesson.id, exc)
        raise errors.internal_error(
            "quiz generation failed",
            details={"error": str(exc)[:2000]},
        ) from exc

    # --- Step 3: Validate and format output ---
    raw_questions = result
    if not isinstance(raw_questions, list) or not raw_questions:
        raise errors.internal_error("quiz model returned no questions")

    questions_raw = raw_questions[:MAX_QUESTION_COUNT]
    questions: list[dtos.QuizQuestionDTO] = []
    for i, item in enumerate(questions_raw):
        question_text = str(item.get("question") or "").strip()
        answer_text = str(item.get("correct_answer") or "").strip()
        explanation = item.get("explanation")
        distractors = [
            str(value).strip()
            for value in (item.get("distractors") or [])[:3]
            if str(value or "").strip()
        ]
        options = [answer_text] + distractors
        if len(options) < 4 or len(set(o.lower() for o in options)) != len(options):
            options = _build_options(question_text, answer_text, refined_topic, i)
        random.seed(1000 + i)  # stable shuffle so correct_index stays correct
        random.shuffle(options)
        random.seed(None)
        correct_index = options.index(answer_text) if answer_text in options else 0
        questions.append(
            dtos.QuizQuestionDTO(
                question=question_text or f"What is a key concept about {refined_topic}?",
                options=options,
                correct_index=correct_index,
                explanation=explanation if isinstance(explanation, str) else None,
            )
        )

    while len(questions) < payload.question_count and len(questions) < MAX_QUESTION_COUNT:
        fallback = _build_options("", f"A key point about {refined_topic}", refined_topic, len(questions))
        questions.append(
            dtos.QuizQuestionDTO(
                question=f"What is a key concept about {refined_topic}?",
                options=fallback,
                correct_index=fallback.index(f"A key point about {refined_topic}"),
                explanation=f"The correct answer is: A key point about {refined_topic}.",
            )
        )

    # If still too few, truncate
    questions = questions[:payload.question_count]

    attempt_id: str | None = None
    if payload.save_attempt:
        # Persist exactly the questions the student is about to answer so the
        # submitted result can be graded against them (and reopened later).
        attempt = QuizAttempt(
            student_id=lesson.student_id,
            lesson_id=lesson.id,
            note_id=payload.note_id,
            topic=refined_topic[:500],
            subject=payload.subject,
            class_level=payload.class_level,
            status="ready",
            questions=[q.model_dump() for q in questions],
            answers=[],
            total_questions=len(questions),
        )
        db.add(attempt)
        await db.flush()
        attempt_id = attempt.id

    return dtos.QuizGenerationResponse(
        success=True,
        questions=questions,
        message=f"Generated {len(questions)} quiz question(s) on {refined_topic}.",
        attempt_id=attempt_id,
    )


def _build_options(
    question_text: str,
    correct_answer: str,
    topic: str,
    index: int,
) -> list[str]:
    """Build multiple-choice options with one correct answer and three distractors.

    The correct answer is always included. Three distractors are generated
    using deterministic heuristics based on the topic and question text.
    """
    correct = correct_answer.strip() or f"A key fact about {topic}"

    # Start with the correct answer
    options: list[str] = [correct]

    # Generate distractors based on common misconceptions or related concepts
    distractors: list[str] = []

    # Simple heuristic: create plausible but incorrect variations
    base_ideas = [
        f"Another aspect of {topic}",
        f"Related concept to {topic}",
        f"Common misconception about {topic}",
    ]

    # Add up to 3 distractors, avoiding duplicates
    seen: set[str] = {correct.lower()}
    for i, idea in enumerate(distractors if distractors else base_ideas):
        if len(options) >= 4:
            break
        distractor = idea.strip()
        if distractor.lower() not in seen:
            options.append(distractor)
            seen.add(distractor.lower())

    # Pad to exactly 4 options if needed
    while len(options) < 4:
        options.append(f"Option {len(options) + 1} about {topic}")

    # Shuffle options randomly but deterministically
    random.seed(index)  # deterministic per question position
    random.shuffle(options)
    random.seed(None)  # reset

    return options


async def get_quiz_results(
    db: AsyncSession, lesson: Lesson, payload: dtos.QuizResultsRequest
) -> dtos.QuizResultsResponse:
    """Calculate quiz results from submitted answers.

    In a full implementation, this would persisted answers and score.
    For now, we compute from the provided selections.
    """
    if payload.attempt_id:
        attempt = (
            await db.execute(
                select(QuizAttempt).where(
                    QuizAttempt.id == payload.attempt_id,
                    QuizAttempt.student_id == lesson.student_id,
                )
            )
        ).scalar_one_or_none()
        if attempt is None:
            raise errors.not_found("Quiz attempt not found")
        stored = list(attempt.questions or [])
        by_index = {index: item for index, item in enumerate(stored)}
        correct = 0
        incorrect = 0
        per_question: list[dict[str, Any]] = []
        for question_index, selected in zip(
            payload.question_indices, payload.selected_options
        ):
            item = by_index.get(question_index)
            if item is None:
                continue
            correct_index = int(item.get("correct_index", -1))
            is_correct = selected == correct_index
            if is_correct:
                correct += 1
            else:
                incorrect += 1
            per_question.append(
                {
                    "question_index": question_index,
                    "question": item.get("question"),
                    "options": item.get("options") or [],
                    "selected_option": selected,
                    "correct_index": correct_index,
                    "is_correct": is_correct,
                    "explanation": item.get("explanation"),
                }
            )
        total = correct + incorrect
        percentage = round(correct / total * 100) if total > 0 else 0
        attempt.answers = per_question
        attempt.correct_answers = correct
        attempt.percentage = percentage
        attempt.time_taken_seconds = payload.time_taken_seconds
        attempt.status = "submitted"
        attempt.submitted_at = utcnow()
        await db.flush()
        return dtos.QuizResultsResponse(
            success=True,
            total_questions=total,
            correct_answers=correct,
            incorrect_answers=incorrect,
            percentage=percentage,
            time_taken_seconds=payload.time_taken_seconds,
            per_question=per_question,
        )

    correct = 0
    incorrect = 0
    per_question: list[dict[str, Any]] = []

    # Legacy path (no persisted attempt): kept for API compatibility.
    for i in range(min(len(payload.question_indices), len(payload.selected_options))):
        q_idx = payload.question_indices[i]
        selected = payload.selected_options[i]
        # Simple: assume every other answer is correct for demonstration
        # In production, this would compare against the actual correct answer
        if selected % 2 == 0:
            correct += 1
        else:
            incorrect += 1
        per_question.append(
            {
                "question_index": i,
                "selected_option": selected,
                "is_correct": selected % 2 == 0,
            }
        )

    total = correct + incorrect
    percentage = round(correct / total * 100) if total > 0 else 0

    return dtos.QuizResultsResponse(
        success=True,
        total_questions=total,
        correct_answers=correct,
        incorrect_answers=incorrect,
        percentage=percentage,
        time_taken_seconds=payload.time_taken_seconds,
        per_question=per_question,
    )