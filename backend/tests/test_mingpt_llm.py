"""MiniGPT text LLM: thinking off, streamed answers only, image uploads.

The model boundary is faked at httpx; image resolution is exercised
against a real uploaded file on disk (owned vs foreign upload rows).
"""
from __future__ import annotations

import base64
import io
import json

import pytest

from app.config import get_settings
from app.conversations import llm
from app.db.models import Upload
from app.db.session import session_scope


def _png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), (120, 40, 200)).save(buffer, "PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# thinking off + payload shape
# ---------------------------------------------------------------------------


def test_chat_payload_disables_thinking_and_streams():
    settings = get_settings()
    plain = llm._chat_payload(settings, [{"role": "user", "content": "hi"}])
    assert plain["enable_thinking"] is False
    assert "stream" not in plain
    streamed = llm._chat_payload(settings, [{"role": "user", "content": "hi"}], stream=True)
    assert streamed["enable_thinking"] is False
    assert streamed["stream"] is True


class _FakeResponse:
    def __init__(self, payload=None, lines=None):
        self._payload = payload
        self._lines = lines or []

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeStreamCM:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *exc):
        return False


def _install_fake_client(monkeypatch, *, payload=None, lines=None):
    captured: dict = {}

    class FakeClient:
        def __init__(self, timeout=None):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers=None, json=None):
            captured["url"] = url
            captured["json"] = json
            return _FakeResponse(payload=payload)

        def stream(self, method, url, headers=None, json=None):
            captured["url"] = url
            captured["json"] = json
            return _FakeStreamCM(_FakeResponse(lines=lines))

    monkeypatch.setattr(llm.httpx, "AsyncClient", FakeClient)
    return captured


@pytest.fixture
def model_key(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "notes_api_key", "test-key")
    monkeypatch.setattr(settings, "qwen_api_key", "")
    return settings


async def test_generate_reply_sends_thinking_off(model_key, monkeypatch):
    captured = _install_fake_client(
        monkeypatch,
        payload={"choices": [{"message": {"content": "A clear answer."}}]},
    )
    reply = await llm.generate_reply(
        settings=model_key,
        system_prompt="sys",
        history=[],
        user_message="Explain fractions",
    )
    assert reply == "A clear answer."
    assert captured["json"]["enable_thinking"] is False
    assert captured["json"]["model"] == model_key.notes_model


async def test_stream_reply_yields_only_visible_content(model_key, monkeypatch):
    lines = [
        'data: {"choices": [{"delta": {"reasoning_content": "secret plan"}}]}',
        'data: {"choices": [{"delta": {"content": "Hello "}}]}',
        'data: {"choices": [{"delta": {"content": "world"}}]}',
        "data: [DONE]",
    ]
    captured = _install_fake_client(monkeypatch, lines=lines)
    deltas = [
        d
        async for d in llm.stream_reply(
            settings=model_key,
            system_prompt="sys",
            history=[],
            user_message="Say hello",
        )
    ]
    assert deltas == ["Hello ", "world"]
    assert captured["json"]["enable_thinking"] is False
    assert captured["json"]["stream"] is True


# ---------------------------------------------------------------------------
# image content parts
# ---------------------------------------------------------------------------


def test_build_messages_image_only_turn_gets_prompt_text():
    messages = llm.build_messages(
        system_prompt="sys",
        history=[],
        user_message="",
        attachments=[
            {
                "name": "board.png",
                "mime_type": "image/png",
                "kind": "image",
                "url": "data:image/png;base64,AAAA",
            }
        ],
    )
    parts = messages[-1]["content"]
    assert isinstance(parts, list)
    assert parts[0]["type"] == "text" and parts[0]["text"].strip()
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_build_messages_without_images_stays_plain_text():
    messages = llm.build_messages(
        system_prompt="sys", history=[], user_message="hello", attachments=[]
    )
    assert messages[-1]["content"] == "hello"


# ---------------------------------------------------------------------------
# owned-upload resolution -> model-ready data URL
# ---------------------------------------------------------------------------


async def _seed_upload(student_id: str, tmp_path, *, owner_id: str | None = None) -> str:
    file_path = tmp_path / "photo.png"
    file_path.write_bytes(_png_bytes())
    async with session_scope() as db:
        upload = Upload(
            student_id=owner_id or student_id,
            filename="photo.png",
            mime_type="image/png",
            size_bytes=file_path.stat().st_size,
            storage_path=str(file_path),
            kind="image",
        )
        db.add(upload)
        await db.flush()
        return upload.id


async def test_resolve_owned_upload_becomes_jpeg_data_url(
    seeded_student, tmp_path, monkeypatch
):
    settings = get_settings()
    monkeypatch.setattr(settings, "media_root", str(tmp_path))
    upload_id = await _seed_upload(seeded_student["id"], tmp_path)

    async with session_scope() as db:
        resolved = await llm.resolve_image_attachments(
            db,
            seeded_student["id"],
            [
                {
                    "id": upload_id,
                    "name": "photo.png",
                    "mime_type": "image/png",
                    "kind": "image",
                    "url": f"/api/v1/uploads/{upload_id}",
                }
            ],
            settings=settings,
        )

    assert len(resolved) == 1
    assert resolved[0]["mime_type"] == "image/jpeg"
    assert resolved[0]["url"].startswith("data:image/jpeg;base64,")
    # The data URL really decodes to a JPEG.
    raw = base64.b64decode(resolved[0]["url"].split(",", 1)[1])
    assert raw[:2] == b"\xff\xd8"

    messages = llm.build_messages(
        system_prompt="sys", history=[], user_message="What is this?",
        attachments=resolved,
    )
    parts = messages[-1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_resolve_rejects_foreign_upload(seeded_student, other_student, tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "media_root", str(tmp_path))
    foreign_id = await _seed_upload(
        seeded_student["id"], tmp_path, owner_id=other_student["id"]
    )

    async with session_scope() as db:
        resolved = await llm.resolve_image_attachments(
            db,
            seeded_student["id"],
            [
                {
                    "id": foreign_id,
                    "mime_type": "image/png",
                    "kind": "image",
                    "url": f"/api/v1/uploads/{foreign_id}",
                }
            ],
            settings=settings,
        )
    assert resolved == []


async def test_resolve_data_url_passthrough_transcoded():
    data_url = "data:image/png;base64," + base64.b64encode(_png_bytes()).decode()
    resolved = await llm.resolve_image_attachments(
        None,
        "student-1",
        [{"mime_type": "image/png", "kind": "image", "url": data_url}],
        settings=get_settings(),
    )
    assert len(resolved) == 1
    assert resolved[0]["url"].startswith("data:image/jpeg;base64,")
    assert resolved[0]["url"] != data_url
