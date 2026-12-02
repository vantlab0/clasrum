"""Feature-specific generation descriptions and bounded image input."""
from __future__ import annotations

import pytest

from app.contracts import dtos
from app.learning_context import service as learning_context
from app.quiz import generator as quiz_generator
from app.quiz.generator import _QUIZ_SYSTEM_PROMPT
from app.flashcards import generator as flashcard_generator


def test_each_feature_has_a_unique_description_prompt():
    prompts = learning_context._SYSTEM_PROMPTS
    assert set(prompts) == {"lesson", "flashcards", "quiz"}
    assert len(set(prompts.values())) == 3
    assert "LIVE TUTOR" in prompts["lesson"]
    assert "FLASHCARDS" in prompts["flashcards"]
    assert "MULTIPLE-CHOICE QUIZ" in prompts["quiz"]


def test_feature_specific_offline_descriptions_differ():
    lesson = learning_context._offline_description("Cells", "high_school", "lesson")
    cards = learning_context._offline_description("Cells", "high_school", "flashcards")
    quiz = learning_context._offline_description("Cells", "high_school", "quiz")
    assert lesson.startswith("Teach ")
    assert "flashcards" in cards
    assert "multiple-choice quiz" in quiz
    assert lesson != cards != quiz


def test_learning_context_request_validates_images_and_feature():
    payload = dtos.LearningContextRequest(
        topic="Photosynthesis",
        learning_level="high_school",
        feature="quiz",
        images=["data:image/png;base64,AAAA"],
    )
    assert payload.feature == "quiz"
    assert payload.images == ["data:image/png;base64,AAAA"]
    with pytest.raises(ValueError):
        dtos.LearningContextRequest(topic="X", images=["https://evil.example/x.png"])


def test_image_content_parts_are_built_for_multimodal_requests():
    content = learning_context._user_content(
        "Cells", "high_school", "flashcards", ["data:image/jpeg;base64,AAAA"]
    )
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "flashcards" in content[0]["text"].lower()
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_quiz_prompt_is_not_the_flashcard_prompt():
    assert "MULTIPLE-CHOICE quiz questions" in _QUIZ_SYSTEM_PROMPT
    assert "distractors" in _QUIZ_SYSTEM_PROMPT
    assert "flashcard" not in _QUIZ_SYSTEM_PROMPT.lower()
    assert "NOT a quiz" in flashcard_generator._LLM_SYSTEM_PROMPT
