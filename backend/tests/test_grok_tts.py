"""Tutor speech generation: Grok TTS adapter and streaming coordinator."""
from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.teaching.errors import (
    SpeechCancelled,
    SpeechProviderError,
    SpeechProviderNotConfigured,
)
from app.teaching.speech import (
    GrokTtsProvider,
    MockSpeechProvider,
    SpeechChunk,
    SpeechCoordinator,
    SpeechSynthesisRequest,
)


def _settings(**overrides) -> Settings:
    values = {
        "database_url": "sqlite+aiosqlite:///./unit.db",
        "grok_tts_api_key": "",
        "grok_tts_streaming": False,
        "qwen_api_key": "",
    }
    values.update(overrides)
    return Settings(**values)


def _request(text: str = "Imagine pushing a box.") -> SpeechSynthesisRequest:
    return SpeechSynthesisRequest(
        text=text, lesson_id="lesson_1", segment_id="seg_1", utterance_id="utt_1"
    )


@pytest.mark.asyncio
async def test_grok_tts_requires_configuration():
    provider = GrokTtsProvider(_settings())
    with pytest.raises(SpeechProviderNotConfigured):
        async for _ in provider.synthesize(_request()):
            pass


@pytest.mark.asyncio
async def test_grok_tts_streams_pcm_chunks_with_sequence():
    pcm = b"\x01\x00" * 7000  # 14000 bytes -> 4800 + 4800 + 4400
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/tts")
        assert request.headers["authorization"] == "Bearer test-key"
        import json

        seen.append(json.loads(request.content))
        return httpx.Response(200, content=pcm, headers={"content-type": "audio/pcm"})

    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key"),
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert [chunk.sequence for chunk in chunks] == [0, 1, 2]
    assert sum(len(chunk.audio) for chunk in chunks) == len(pcm)
    assert all(chunk.utterance_id == "utt_1" for chunk in chunks)
    assert seen[0]["voice_id"] == "helios"
    assert seen[0]["language"] == "en"
    assert seen[0]["output_format"] == {"codec": "pcm", "sample_rate": 24000}


@pytest.mark.asyncio
async def test_grok_tts_accepts_documented_json_audio_envelope():
    import base64
    import json

    payload = b"\x02\x00" * 5000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(
                {"audio": base64.b64encode(payload).decode(), "content_type": "audio/pcm", "duration": 0.2}
            ).encode(),
        )

    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key"),
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert b"".join(chunk.audio for chunk in chunks) == payload
    assert [chunk.sequence for chunk in chunks] == list(range(len(chunks)))


@pytest.mark.asyncio
async def test_grok_tts_recovers_after_provider_error():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, content=b"boom")
        return httpx.Response(200, content=b"\x00\x00" * 3000, headers={"content-type": "audio/pcm"})

    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(SpeechProviderError):
        async for _ in provider.synthesize(_request()):
            pass
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert chunks and b"".join(chunk.audio for chunk in chunks) == b"\x00\x00" * 3000


@pytest.mark.asyncio
async def test_grok_tts_http_failure_is_explicit():
    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key"),
        transport=httpx.MockTransport(lambda request: httpx.Response(500, content=b"boom")),
    )
    with pytest.raises(SpeechProviderError, match="500"):
        async for _ in provider.synthesize(_request()):
            pass


class _DuplicateChunkProvider:
    name = "duplicate"

    async def synthesize(self, request):
        for sequence in (0, 0, 1):
            yield SpeechChunk(
                utterance_id=request.utterance_id,
                segment_id=request.segment_id,
                sequence=sequence,
                audio=b"\x00\x00",
                sample_rate=24000,
            )


@pytest.mark.asyncio
async def test_coordinator_drops_duplicate_chunks():
    coordinator = SpeechCoordinator(_DuplicateChunkProvider())
    sequences = [chunk.sequence async for chunk in coordinator.stream(_request())]
    assert sequences == [0, 1]
    assert coordinator.completed("utt_1")
    assert coordinator.chunks_sent == 2
    assert coordinator.audio_seconds > 0


@pytest.mark.asyncio
async def test_coordinator_cancellation_stops_generation():
    coordinator = SpeechCoordinator(MockSpeechProvider(chunk_count=3))
    coordinator.cancel("utt_1")
    with pytest.raises(SpeechCancelled):
        async for _ in coordinator.stream(_request()):
            pass


class FakeWs:
    """Scripted TTS WebSocket for streaming tests."""

    def __init__(self, events: list) -> None:
        self.events = list(events)
        self.sent: list[dict] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    async def send(self, payload: str) -> None:
        import json

        self.sent.append(json.loads(payload))

    async def recv(self):
        item = self.events.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _ws_connect(ws: FakeWs, holder: dict | None = None):
    def connect(url: str, **kwargs):
        if holder is not None:
            holder["url"] = url
            holder["kwargs"] = kwargs
        return ws

    return connect


@pytest.mark.asyncio
async def test_grok_tts_websocket_streams_ordered_chunks():
    import base64
    import json

    first, second = b"\x01\x00" * 3000, b"\x02\x00" * 1000
    ws = FakeWs(
        [
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(first).decode()}),
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(second).decode()}),
            json.dumps({"type": "audio.done"}),
        ]
    )
    holder: dict = {}
    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key", grok_tts_streaming=True),
        ws_connect=_ws_connect(ws, holder),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert b"".join(chunk.audio for chunk in chunks) == first + second
    assert [chunk.sequence for chunk in chunks] == [0, 1]
    assert ws.sent == [
        {"type": "text.delta", "delta": "Imagine pushing a box."},
        {"type": "text.done"},
    ]
    assert "voice=helios" in holder["url"] and "codec=pcm" in holder["url"]
    assert holder["kwargs"]["additional_headers"]["Authorization"].startswith("Bearer ")


@pytest.mark.asyncio
async def test_grok_tts_websocket_carries_dangling_pcm_byte():
    import base64
    import json

    # The provider may split a PCM16 sample across two frames. Dropping the
    # dangling byte (the old behaviour) byte-swaps the rest of the frame into
    # noise; carrying it keeps the stream sample-aligned.
    first, second = b"\x01\x02\x03", b"\x04\x05\x06\x07"
    ws = FakeWs(
        [
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(first).decode()}),
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(second).decode()}),
            json.dumps({"type": "audio.done"}),
        ]
    )
    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key", grok_tts_streaming=True),
        ws_connect=_ws_connect(ws),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    # The final dangling byte has no partner and is dropped, never shifted.
    assert b"".join(chunk.audio for chunk in chunks) == b"\x01\x02\x03\x04\x05\x06"


@pytest.mark.asyncio
async def test_grok_tts_websocket_error_event_is_explicit():
    import json

    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key", grok_tts_streaming=True),
        ws_connect=_ws_connect(FakeWs([json.dumps({"type": "error", "message": "bad voice"})])),
    )
    with pytest.raises(SpeechProviderError, match="bad voice"):
        async for _ in provider.synthesize(_request()):
            pass


@pytest.mark.asyncio
async def test_grok_tts_websocket_falls_back_to_rest_before_audio():
    class FailingWs:
        async def __aenter__(self):
            raise OSError("no route")

        async def __aexit__(self, *exc):
            return None

    pcm = b"\x03\x00" * 4000
    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key", grok_tts_streaming=True),
        ws_connect=lambda url, **kwargs: FailingWs(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=pcm, headers={"content-type": "audio/pcm"})
        ),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert b"".join(chunk.audio for chunk in chunks) == pcm


@pytest.mark.asyncio
async def test_grok_tts_websocket_closes_on_cancellation():
    import base64
    import json

    ws = FakeWs(
        [
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(b"\x01\x00" * 100).decode()}),
            json.dumps({"type": "audio.delta", "delta": base64.b64encode(b"\x02\x00" * 100).decode()}),
        ]
    )
    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key", grok_tts_streaming=True),
        ws_connect=_ws_connect(ws),
    )
    generator = provider.synthesize(_request())
    first = await generator.__anext__()
    assert first.sequence == 0
    await generator.aclose()
    assert ws.closed
