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

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/audio/speech")
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(200, content=pcm)

    provider = GrokTtsProvider(
        _settings(grok_tts_api_key="test-key"),
        transport=httpx.MockTransport(handler),
    )
    chunks = [chunk async for chunk in provider.synthesize(_request())]
    assert [chunk.sequence for chunk in chunks] == [0, 1, 2]
    assert sum(len(chunk.audio) for chunk in chunks) == len(pcm)
    assert all(chunk.utterance_id == "utt_1" for chunk in chunks)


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
