"""Optional lesson description: AI helper, persistence, tutor context."""
from __future__ import annotations


async def test_learning_context_endpoint_returns_topic_specific_brief(
    client, seeded_student, auth_headers
):
    response = await client.post(
        "/api/v1/ai/learning-context",
        json={"topic": "Photosynthesis", "learning_level": "beginner"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    description = response.json()["description"]
    assert "photosynthesis" in description.lower()
    assert len(description) >= 40


async def test_learning_context_requires_auth(client):
    response = await client.post(
        "/api/v1/ai/learning-context",
        json={"topic": "Photosynthesis"},
    )
    assert response.status_code == 401


_TINY_JPEG = "data:image/jpeg;base64,/9j/4AAQ"


async def test_describe_images_endpoint_returns_text_equivalent(monkeypatch, client, seeded_student, auth_headers):
    import app.api.ai as ai_module

    async def fake_describe(images, settings):
        assert images == [_TINY_JPEG]
        return "Solving quadratics", "Problem: solve $x^2 = 4$"

    monkeypatch.setattr(ai_module, "describe_images_detailed", fake_describe)
    response = await client.post(
        "/api/v1/ai/describe-images",
        json={"images": [_TINY_JPEG]},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    assert response.json()["description"] == "Problem: solve $x^2 = 4$"
    assert response.json()["title"] == "Solving quadratics"


async def test_describe_images_endpoint_503_when_unavailable(monkeypatch, client, seeded_student, auth_headers):
    import app.api.ai as ai_module

    async def fake_describe(images, settings):
        return None, None

    monkeypatch.setattr(ai_module, "describe_images_detailed", fake_describe)
    response = await client.post(
        "/api/v1/ai/describe-images",
        json={"images": [_TINY_JPEG]},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 503, response.text


async def test_describe_images_service_sends_image_url_parts(monkeypatch):
    import httpx as httpx_module

    from app.config import get_settings
    from app.learning_context.service import describe_images

    captured: dict = {}

    class _FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "Given $v = 10\\,\\text{m/s}$"}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["body"] = json
            return _FakeResponse()

    monkeypatch.setattr(httpx_module, "AsyncClient", _FakeClient)
    from app.config import Settings as _Settings

    settings = _Settings(qwen_api_key="test-key")
    result = await describe_images([_TINY_JPEG], settings)
    assert result == "Given $v = 10\\,\\text{m/s}$"
    messages = captured["body"]["messages"]
    assert "LaTeX" in messages[0]["content"]
    parts = messages[1]["content"]
    assert parts[0]["type"] == "text"
    assert parts[1] == {"type": "image_url", "image_url": {"url": _TINY_JPEG}}


def test_image_data_url_canonicalization_accepts_jpg_png_variants():
    """jpeg/jpg/png (and picker naming variants, URL-safe base64) all pass
    validation and are rewritten with the canonical mime type."""
    from app.contracts.dtos import _validate_image_data_urls

    out = _validate_image_data_urls([
        "data:image/jpg;base64,/9j/4AAQ",
        "data:image/x-png;base64,iVBORw0KGgo=",
        "data:image/PNG;base64,iVBORw0KGgo",
    ])
    assert out == [
        "data:image/jpeg;base64,/9j/4AAQ",
        "data:image/png;base64,iVBORw0KGgo=",
        "data:image/png;base64,iVBORw0KGgo",
    ]

    from app.learning_context.service import _normalize_image_for_model, _split_image_title

    # Undecodable bytes pass through unchanged instead of failing the upload.
    assert _normalize_image_for_model(_TINY_JPEG) == _TINY_JPEG
    title, description = _split_image_title("TITLE: Algebra basics\n\nProblem: solve $x=1$")
    assert title == "Algebra basics"
    assert description == "Problem: solve $x=1$"
    title, description = _split_image_title("Problem: no title line here")
    assert title is None and description == "Problem: no title line here"


async def test_create_lesson_describes_images_and_drops_raw(monkeypatch, client, seeded_student, auth_headers):
    """Server fallback: images at creation are described to text (replacing
    the description, user note appended), raw images are not stored for
    realtime delivery."""
    import app.learning_context as lc_module
    from app.db.models import Lesson
    from app.db.session import session_scope

    async def fake_describe(images, settings):
        return "Problem: $F = ma$ find $a$"

    monkeypatch.setattr(lc_module, "describe_images", fake_describe)
    response = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Newton laws",
            "learning_level": "high_school",
            "duration_minutes": 20,
            "description": "please focus on examples",
            "images": [_TINY_JPEG],
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    lesson_id = response.json()["id"]
    async with session_scope() as db:
        row = await db.get(Lesson, lesson_id)
        assert row.learning_description.startswith("Problem: $F = ma$")
        assert "please focus on examples" in row.learning_description
        meta = row.session_metadata or {}
        assert meta.get("image_described") is True
        assert "attached_images" not in meta


async def test_create_lesson_pre_described_images_skip_server_describe(monkeypatch, client, seeded_student, auth_headers):
    import app.learning_context as lc_module
    from app.db.models import Lesson
    from app.db.session import session_scope

    async def boom(images, settings):  # pragma: no cover - must not run
        raise AssertionError("server must not re-describe UI-described images")

    monkeypatch.setattr(lc_module, "describe_images", boom)
    response = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Newton laws",
            "learning_level": "high_school",
            "duration_minutes": 20,
            "description": "Problem: $F = ma$ find $a$",
            "images": [_TINY_JPEG],
            "images_described": True,
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    async with session_scope() as db:
        row = await db.get(Lesson, response.json()["id"])
        assert row.learning_description == "Problem: $F = ma$ find $a$"
        meta = row.session_metadata or {}
        assert meta.get("image_described") is True
        assert "attached_images" not in meta


async def test_estimate_lesson_duration_parses_and_clamps(monkeypatch):
    import httpx as httpx_module

    from app.config import Settings as _Settings
    from app.learning_context.service import estimate_lesson_duration

    class _FakeResponse:
        def __init__(self, content):
            self._content = content

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}

    class _FakeClient:
        content = "45"

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers=None, json=None):
            return _FakeResponse(type(self).content)

    monkeypatch.setattr(httpx_module, "AsyncClient", _FakeClient)
    settings = _Settings(qwen_api_key="test-key")
    assert await estimate_lesson_duration("Calculus", "beginner", None, settings) == 45
    _FakeClient.content = "7 minutes"
    assert await estimate_lesson_duration("Calculus", "beginner", None, settings) == 5
    _FakeClient.content = "400"
    assert await estimate_lesson_duration("Calculus", "beginner", None, settings) == 180


async def test_create_lesson_estimates_duration_when_omitted(monkeypatch, client, seeded_student, auth_headers):
    import app.learning_context as lc_module

    async def fake_estimate(topic, learning_level, description, settings):
        return 35

    monkeypatch.setattr(lc_module, "estimate_lesson_duration", fake_estimate)
    response = await client.post(
        "/api/v1/lessons",
        json={
            "topic": "Newton laws",
            "learning_level": "high_school",
            "duration_minutes": None,
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    assert response.json()["duration_minutes"] == 35


async def test_lesson_description_is_persisted(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(
        seeded_student,
        description="Focus on intuition before formulas.",
    )
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == "Focus on intuition before formulas."


def test_teacher_instructions_include_learning_description():
    from app.voice.prompts import build_tutor_instructions

    instructions = build_tutor_instructions(
        topic="Calculus",
        learning_level="beginner",
        learning_context="Emphasise visual intuition before derivatives.",
    )
    assert "Emphasise visual intuition before derivatives." in instructions
    assert "write_to_board" in instructions
    assert "draw_on_board" in instructions
    # Delivery personality: slow, expressive and playful without changing the
    # teaching architecture.
    assert "Speak slowly" in instructions
    assert "playful" in instructions.lower()
    assert "joke" in instructions.lower()


async def test_flashcard_generation_accepts_description(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(seeded_student, topic="Cell biology")
    response = await client.post(
        f"/api/v1/lessons/{lesson['id']}/flashcards/generate",
        json={
            "topic": "Cell biology",
            "description": "Emphasise the difference between mitosis and meiosis.",
            "card_count": 12,
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == (
            "Emphasise the difference between mitosis and meiosis."
        )


async def test_quiz_generation_accepts_description(
    client, seeded_student, auth_headers, make_lesson
):
    from app.db.models import Lesson
    from app.db.session import session_scope

    lesson = await make_lesson(seeded_student, topic="Cell biology")
    response = await client.post(
        f"/api/v1/lessons/{lesson['id']}/quiz/generate",
        json={
            "topic": "Cell biology",
            "question_count": 5,
            "duration_minutes": 5,
            "description": "Focus on the stages of mitosis.",
        },
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    assert response.json()["questions"]
    async with session_scope() as db:
        row = await db.get(Lesson, lesson["id"])
        assert row.learning_description == "Focus on the stages of mitosis."


def test_generation_prompt_includes_learning_context():
    from types import SimpleNamespace

    from app.config import get_settings
    from app.contracts import dtos
    from app.flashcards.context import FlashcardContext
    from app.flashcards.generator import _build_user_prompt

    context = FlashcardContext(
        lesson=SimpleNamespace(learning_description="Explain osmosis visually."),
        plan=dtos.LessonPlan(objectives=["Understand osmosis"]),
        transcript=[],
        board_elements=[
            {
                "element_id": "e1",
                "type": "write_text",
                "payload": {"text": "Osmosis moves water across a membrane"},
            }
        ],
    )
    prompt = _build_user_prompt(
        context, get_settings(), "Osmosis", "Biology", "high_school", 5
    )
    assert "Explain osmosis visually." in prompt
    assert "Osmosis moves water across a membrane" in prompt


def test_tutor_prompt_enforces_board_discipline_and_solution_mode():
    from app.voice.prompts import build_tutor_instructions

    detailed = build_tutor_instructions(topic="Calculus")
    assert "at most ONE or TWO headings" in detailed
    assert "Never promise board content" in detailed
    assert "never several lines back to back" in detailed
    assert "Never pre-write a solution" in detailed
    assert "SOLUTION ONLY" not in detailed
    solution = build_tutor_instructions(topic="Calculus", teaching_mode="solution_only")
    assert "SOLUTION ONLY" in solution
    assert "one line at a time" in solution
