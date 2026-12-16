"""Speech generation (Grok TTS) and student ASR provider adapters."""
from __future__ import annotations

import io
import wave

import httpx
import pytest

from app.config import Settings
from app.teaching.asr import AsrRequest, HttpAsrProvider, MAX_TURN_SECONDS, wav_bytes
from app.teaching.errors import (
    AsrProviderError,
    AsrProviderNotConfigured,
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
        "asr_api_key": "",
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
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, content=b"boom")
        ),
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
    sequences = [
        chunk.sequence
        async for chunk in coordinator.stream(_request())
    ]
    assert sequences == [0, 1]
    assert coordinator.completed("utt_1")


@pytest.mark.asyncio
async def test_coordinator_cancellation_stops_generation():
    coordinator = SpeechCoordinator(MockSpeechProvider(chunk_count=3))
    coordinator.cancel("utt_1")
    with pytest.raises(SpeechCancelled):
        async for _ in coordinator.stream(_request()):
            pass


def test_wav_bytes_is_valid_container():
    pcm = b"\x00\x01" * 160
    data = wav_bytes(pcm, sample_rate=16000)
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(160) == pcm


@pytest.mark.asyncio
async def test_asr_requires_configuration():
    provider = HttpAsrProvider(_settings())
    with pytest.raises(AsrProviderNotConfigured):
        await provider.transcribe(AsrRequest(audio=b"\x00\x00" * 10))


@pytest.mark.asyncio
async def test_asr_posts_wav_and_returns_transcript():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path.endswith("/audio/transcriptions")
        assert b"turn.wav" in request.content
        return httpx.Response(200, json={"text": "What is acceleration?", "language": "en"})

    provider = HttpAsrProvider(
        _settings(asr_api_key="asr-key"),
        transport=httpx.MockTransport(handler),
    )
    result = await provider.transcribe(
        AsrRequest(audio=b"\x00\x00" * 800, sample_rate=16000, lesson_id="lesson_1")
    )
    assert result.text == "What is acceleration?"
    assert result.language == "en"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_asr_http_error_is_explicit():
    provider = HttpAsrProvider(
        _settings(asr_api_key="asr-key"),
        transport=httpx.MockTransport(lambda request: httpx.Response(502, text="bad gateway")),
    )
    with pytest.raises(AsrProviderError, match="502"):
        await provider.transcribe(AsrRequest(audio=b"\x00\x00" * 10))


@pytest.mark.asyncio
async def test_asr_rejects_absurdly_long_turn():
    provider = HttpAsrProvider(
        _settings(asr_api_key="asr-key"),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"text": "x"})),
    )
    too_long = b"\x00\x00" * 16000 * (MAX_TURN_SECONDS + 1)
    with pytest.raises(AsrProviderError, match="too long"):
        await provider.transcribe(AsrRequest(audio=too_long, sample_rate=16000))
