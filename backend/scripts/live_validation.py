"""Manual live validation of the Grok + Qwen Flash pipeline.

Runs against the real providers configured in ``backend/.env``:

* Grok Live Voice (speech-to-speech) if ``GROK_LIVE_API_KEY`` is set;
* Qwen 3.7 Flash SVG authoring if a DashScope key is set.

It never prints secrets. Run from ``backend/``:

    .venv/bin/python scripts/live_validation.py

Exit code 0 means every *configured* provider passed. Unconfigured providers
are reported as skipped, never faked. This script makes paid network calls and
is intentionally not collected by pytest.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.drawing.contracts import DrawingRequest  # noqa: E402
from app.drawing.service import SvgDrawingService  # noqa: E402
from app.providers.qwen_flash import build_model_provider  # noqa: E402
from app.voice.grok import GrokSession, GrokSessionConfig  # noqa: E402

TIMEOUT_SECONDS = 60.0


async def validate_grok(settings) -> bool | None:
    if not settings.grok_configured:
        print("[skip] Grok Live Voice: GROK_LIVE_API_KEY is not set")
        return None
    print(f"[run ] Grok Live Voice  model={settings.grok_live_model}")
    config = GrokSessionConfig(
        instructions=(
            "You are validating a classroom voice link. Say one short sentence: "
            "'Grok live voice is connected.' Then stop."
        ),
        tools=[],
        voice=settings.grok_live_voice,
        model=settings.grok_live_model,
        reasoning_effort=settings.grok_live_reasoning_effort,
        input_sample_rate=settings.grok_live_input_sample_rate,
        output_sample_rate=settings.grok_live_output_sample_rate,
        vad_silence_ms=settings.grok_live_vad_silence_ms,
        vad_threshold=settings.grok_live_vad_threshold,
        kickoff_text="Say the validation sentence now.",
    )
    session = GrokSession(settings, config=config)
    audio_bytes = 0
    transcript = ""
    try:
        await asyncio.wait_for(session.connect(), timeout=TIMEOUT_SECONDS)
        deadline = time.monotonic() + TIMEOUT_SECONDS
        async for event in session.iterate():
            etype = str(event.get("type") or "")
            if etype in {"response.output_audio.delta", "response.audio.delta"}:
                audio_bytes += len(str(event.get("delta") or ""))
            elif etype in {
                "response.output_audio_transcript.delta",
                "response.audio_transcript.delta",
            }:
                transcript += str(event.get("delta") or "")
            elif etype == "response.done":
                break
            if time.monotonic() > deadline:
                break
    except Exception as exc:  # noqa: BLE001 - report, never leak a key
        print(f"[fail] Grok Live Voice: {type(exc).__name__}: {exc}")
        return False
    finally:
        await session.close()
    ok = audio_bytes > 0
    print(
        f"[{'pass' if ok else 'fail'}] Grok Live Voice: audio_chunks_b64_bytes={audio_bytes} "
        f"transcript={transcript.strip()[:120]!r}"
    )
    return ok


async def validate_qwen(settings) -> bool | None:
    if not settings.qwen_configured:
        print("[skip] Qwen 3.7 Flash: no DashScope key is set")
        return None
    print(f"[run ] Qwen 3.7 Flash   model={settings.qwen_flash_model} (DRAW)")
    provider = build_model_provider(settings, purpose="drawing")
    service = SvgDrawingService(provider, settings=settings)
    request = DrawingRequest(
        drawing_id="draw_live_validation",
        lesson_id="lesson_live_validation",
        concept="Newton's second law",
        drawing_instruction=(
            "Draw a simple block pushed to the right by an arrow labelled Force, "
            "with the mass labelled m."
        ),
        labels=["Force", "m"],
        complexity="simple",
    )
    try:
        result = await asyncio.wait_for(service.generate(request), timeout=TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - report, never leak a key
        print(f"[fail] Qwen 3.7 Flash: {type(exc).__name__}: {exc}")
        return False
    ok = result.svg_content.strip().startswith("<svg") and result.element_count > 0
    print(
        f"[{'pass' if ok else 'fail'}] Qwen 3.7 Flash: elements={result.element_count} "
        f"attempts={result.attempts} bytes={len(result.svg_content)}"
    )
    return ok


async def main() -> int:
    settings = get_settings()
    results = [
        await validate_grok(settings),
        await validate_qwen(settings),
    ]
    configured = [result for result in results if result is not None]
    if not configured:
        print("Nothing to validate: configure GROK_LIVE_API_KEY and/or a DashScope key.")
        return 0
    return 0 if all(configured) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
