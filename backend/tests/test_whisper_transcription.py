"""Self-hosted Whisper.cpp transcription: no external ASR provider."""
from __future__ import annotations

import importlib.util
import inspect
import json
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.db.session import session_scope
from app.teaching.errors import (
    TranscriptionError,
    TranscriptionTimeout,
    TranscriptionUnavailable,
)
from app.teaching.persistence import record_provider_usage, usage_totals
from app.teaching.transcription import (
    TranscriptionRequest,
    WhisperCppTranscriber,
    resample_pcm16,
    wav_bytes,
)


def _settings(binary: str, model: str, **overrides) -> Settings:
    values = {
        "database_url": "sqlite+aiosqlite:///./unit.db",
        "whisper_binary": binary,
        "whisper_model_path": model,
        "whisper_timeout_seconds": 5.0,
        "whisper_threads": 2,
    }
    values.update(overrides)
    return Settings(**values)


def _model(tmp_path: Path) -> str:
    path = tmp_path / "ggml-base.en.bin"
    path.write_bytes(b"not-a-real-model")
    return str(path)


def _script(tmp_path: Path, body: str, name: str = "fake-whisper") -> str:
    path = tmp_path / name
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)
    return str(path)


def _success_script(tmp_path: Path, marker: Path, text: str = "Hello from the classroom.") -> str:
    body = f"""
import json, sys, wave
args = sys.argv
wav_path = args[args.index('-f') + 1]
with wave.open(wav_path, 'rb') as w:
    info = {{"rate": w.getframerate(), "channels": w.getnchannels(), "width": w.getsampwidth()}}
open({str(marker)!r}, 'w').write(json.dumps({{"args": args, "info": info, "wav_path": wav_path}}))
print({text!r})
"""
    return _script(tmp_path, body)


def _request(audio: bytes = b"\x00\x00" * 16000, sample_rate: int = 16000) -> TranscriptionRequest:
    return TranscriptionRequest(
        audio=audio, sample_rate=sample_rate, lesson_id="lesson_1", turn_id="turn_1"
    )


@pytest.mark.asyncio
async def test_successful_local_transcription_resamples_to_whisper_rate(tmp_path):
    marker = tmp_path / "marker.json"
    binary = _success_script(tmp_path, marker)
    model = _model(tmp_path)
    transcriber = WhisperCppTranscriber(_settings(binary, model))

    # 0.5 s of 48 kHz PCM16: must reach whisper as 16 kHz mono 16-bit WAV.
    result = await transcriber.transcribe(_request(b"\x00\x00" * 24000, sample_rate=48000))

    assert result.text == "Hello from the classroom."
    assert result.provider == "whisper_cpp"
    assert result.language == "en"
    recorded = json.loads(marker.read_text())
    assert recorded["info"] == {"rate": 16000, "channels": 1, "width": 2}
    assert "-l" in recorded["args"] and "en" in recorded["args"]
    assert "-m" in recorded["args"] and model in recorded["args"]
    # The temporary WAV is never left behind.
    assert not Path(recorded["wav_path"]).exists()


@pytest.mark.asyncio
async def test_empty_recording_never_spawns_whisper(tmp_path):
    marker = tmp_path / "marker.json"
    binary = _success_script(tmp_path, marker)
    transcriber = WhisperCppTranscriber(_settings(binary, _model(tmp_path)))

    result = await transcriber.transcribe(_request(b""))
    assert result.text == ""
    assert not marker.exists()
    assert transcriber.metrics.requests == 1
    assert transcriber.metrics.failures == 0


@pytest.mark.asyncio
async def test_invalid_audio_is_rejected_without_spawning(tmp_path):
    marker = tmp_path / "marker.json"
    binary = _success_script(tmp_path, marker)
    transcriber = WhisperCppTranscriber(_settings(binary, _model(tmp_path)))

    with pytest.raises(TranscriptionError, match="sample rate"):
        await transcriber.transcribe(_request(b"\x00\x00" * 100, sample_rate=0))
    with pytest.raises(TranscriptionError, match="too long"):
        await transcriber.transcribe(
            _request(b"\x00\x00" * 16000 * 121, sample_rate=16000)
        )
    assert not marker.exists()
    assert transcriber.metrics.failures == 2


@pytest.mark.asyncio
async def test_whisper_process_failure_is_explicit(tmp_path):
    binary = _script(
        tmp_path,
        "import sys\nsys.stderr.write('failed to load model')\nsys.exit(3)\n",
    )
    transcriber = WhisperCppTranscriber(_settings(binary, _model(tmp_path)))
    with pytest.raises(TranscriptionError, match="code 3"):
        await transcriber.transcribe(_request())
    assert transcriber.metrics.failures == 1


@pytest.mark.asyncio
async def test_whisper_timeout_kills_the_process(tmp_path):
    binary = _script(tmp_path, "import time\ntime.sleep(5)\n")
    transcriber = WhisperCppTranscriber(
        _settings(binary, _model(tmp_path), whisper_timeout_seconds=0.2)
    )
    started = time.monotonic()
    with pytest.raises(TranscriptionTimeout):
        await transcriber.transcribe(_request())
    assert time.monotonic() - started < 3.0
    assert transcriber.metrics.failures == 1


@pytest.mark.asyncio
async def test_cancelled_transcription_kills_the_whisper_process(tmp_path):
    import asyncio

    marker = tmp_path / "finished.marker"
    binary = _script(
        tmp_path,
        f"import time\ntime.sleep(5)\nopen({str(marker)!r}, 'w').write('done')\n",
    )
    transcriber = WhisperCppTranscriber(_settings(binary, _model(tmp_path)))
    task = asyncio.create_task(transcriber.transcribe(_request()))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    assert not marker.exists()


@pytest.mark.asyncio
async def test_missing_binary_or_model_is_unavailable(tmp_path):
    model = _model(tmp_path)
    with pytest.raises(TranscriptionUnavailable, match="binary"):
        await WhisperCppTranscriber(
            _settings(str(tmp_path / "does-not-exist"), model)
        ).transcribe(_request())
    binary = _success_script(tmp_path, tmp_path / "marker.json")
    with pytest.raises(TranscriptionUnavailable, match="model"):
        await WhisperCppTranscriber(
            _settings(binary, str(tmp_path / "missing-model.bin"))
        ).transcribe(_request())


def test_health_reports_binary_and_model_presence(tmp_path):
    binary = _success_script(tmp_path, tmp_path / "marker.json")
    model = _model(tmp_path)
    ready = WhisperCppTranscriber(_settings(binary, model)).health()
    assert ready["ready"] is True and ready["binary_found"] is True and ready["model_found"] is True
    missing = WhisperCppTranscriber(
        _settings(str(tmp_path / "nope"), str(tmp_path / "nope.bin"))
    ).health()
    assert missing["ready"] is False


def test_resample_pcm16_produces_even_16khz_pcm():
    source = b"\x00\x01" * 4800  # 0.1 s at 48 kHz
    out = resample_pcm16(source, 48000)
    assert len(out) % 2 == 0
    assert len(out) == 1600 * 2  # 0.1 s at 16 kHz
    assert resample_pcm16(b"\x01\x02\x03", 16000) == b"\x01\x02"


def test_wav_bytes_is_valid_container():
    import io
    import wave

    pcm = b"\x00\x01" * 160
    data = wav_bytes(pcm, sample_rate=16000)
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(160) == pcm


def test_no_external_asr_provider_remains():
    import app.teaching.transcription as transcription

    assert importlib.util.find_spec("app.teaching.asr") is None
    source = inspect.getsource(transcription)
    assert "httpx" not in source
    assert "audio/transcriptions" not in source
    settings = Settings(database_url="sqlite+aiosqlite:///./unit.db")
    for removed in ("asr_api_key", "asr_base_url", "asr_model", "asr_provider", "asr_timeout_seconds"):
        assert not hasattr(settings, removed), removed


@pytest.mark.asyncio
async def test_whisper_health_endpoint_reports_readiness(client):
    response = await client.get("/healthz/whisper")
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "whisper_cpp"
    for key in ("binary_found", "model_found", "ready", "language"):
        assert key in body


@pytest.mark.asyncio
async def test_usage_metrics_are_recorded_and_persisted(
    client, seeded_student, make_lesson, tmp_path
):
    lesson = await make_lesson(seeded_student)
    marker = tmp_path / "marker.json"
    transcriber = WhisperCppTranscriber(
        _settings(_success_script(tmp_path, marker), _model(tmp_path))
    )
    await transcriber.transcribe(_request())
    with pytest.raises(TranscriptionError):
        await transcriber.transcribe(_request(b"\x00\x00" * 100, sample_rate=1))

    metrics = transcriber.metrics
    assert metrics.requests == 2
    assert metrics.failures == 1
    assert metrics.audio_seconds > 0
    assert metrics.average_latency_ms >= 0

    usage = metrics.to_usage()
    detail = metrics.to_detail()
    async with session_scope() as db:
        await record_provider_usage(
            db,
            provider="whisper_cpp",
            purpose="asr",
            usage=usage,
            detail=detail,
            student_id=seeded_student["id"],
            lesson_id=lesson["id"],
            model="local",
        )
        await db.commit()
        totals = await usage_totals(db, lesson["id"])
    assert totals["whisper_cpp"]["requests"] == 2
    assert totals["whisper_cpp"]["failures"] == 1
    assert totals["whisper_cpp"]["audio_seconds"] > 0
