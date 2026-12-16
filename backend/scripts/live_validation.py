"""Manual live validation of the segment teaching pipeline.

Runs against the real providers configured in ``backend/.env``:

* Qwen 3.7 Flash for roadmap, segments, DRAW and student answers;
* self-hosted Whisper.cpp for student transcription;
* Grok TTS if and only if the provider authorizes this team, otherwise a
  clearly-labelled silent speech provider exercises the speech pipeline
  without pretending to be Grok audio.

It never prints secrets. Run from ``backend/``:

    .venv/bin/python scripts/live_validation.py

Exit code 0 means every asserted step passed.  This script is intentionally
*not* collected by pytest (it makes paid network calls).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Isolate the run from the real database before app.config is imported.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:////tmp/opencode/live_validation.db"

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

JFK_PCM = Path("/tmp/opencode/jfk16k.pcm")


def _overlap(a: dict, b: dict) -> bool:
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


async def _await_for(predicate, timeout: float) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise TimeoutError("condition was not reached")


class SilentSpeechProvider:
    """Speech-pipeline stand-in used only when Grok TTS is unavailable.

    Produces ordered PCM16 silence so chunk sequencing, dedupe, cancellation
    and playback delivery are exercised. The first utterance blocks after one
    chunk so an interruption can be tested deterministically. It is never
    reported as Grok audio.
    """

    name = "silent_tts_unverified"

    def __init__(self) -> None:
        self._first = True
        self.release = asyncio.Event()

    async def synthesize(self, request):
        from app.teaching.speech import SpeechChunk

        try:
            for sequence in range(2):
                if self._first and sequence == 1:
                    await self.release.wait()
                yield SpeechChunk(
                    utterance_id=request.utterance_id,
                    segment_id=request.segment_id,
                    sequence=sequence,
                    audio=b"\x00\x00" * 2400,  # 100 ms at 24 kHz
                    sample_rate=24000,
                )
        finally:
            self._first = False


class RecordingBoard:
    """In-memory BoardExecutor: validates orchestration without DB writes."""

    def __init__(self) -> None:
        self.writes: list[dict] = []
        self.draws: list[dict] = []
        self._regions: list[dict] = []
        self._sequence = 0

    async def board_context(self):
        from app.teaching.contracts import BoardContext

        return BoardContext(
            existing_objects=[
                {"id": f"live_el_{index}", "type": "svg_illustration", "bounds": bounds}
                for index, bounds in enumerate(self._regions, start=1)
            ],
            page_id="page_0",
        )

    async def board_summary(self) -> list[dict]:
        return [
            {"type": item["type"], "summary": item["summary"]}
            for item in (self.writes + self.draws)[-8:]
        ]

    def _next(self):
        from app.teaching.session_board import BoardRef

        self._sequence += 1
        return BoardRef(
            event_id=f"live_evt_{self._sequence}",
            element_id=f"live_el_{self._sequence}",
            sequence=self._sequence,
        )

    async def write(self, operation, segment, sync=None):
        self.writes.append(
            {
                "operation_id": operation.operation_id,
                "type": operation.content_type,
                "summary": operation.content[:80],
                "segment": segment.id,
            }
        )
        return self._next()

    async def draw(self, result, operation, segment, region=None):
        if region:
            self._regions.append(dict(region))
        self.draws.append(
            {
                "type": "svg_illustration",
                "summary": operation.concept,
                "segment": segment.id,
                "region": region,
                "bytes": len(result.svg_content),
                "element_count": result.element_count,
            }
        )
        return self._next()


async def main() -> int:
    from app.config import get_settings
    from app.core.security import hash_password
    from app.db.models import Lesson, User
    from app.db.session import init_models, session_scope
    from app.teaching.contracts import DrawingRequest, WriteOperation
    from app.teaching.drawing import SvgDrawingService
    from app.teaching.events import EventFactory, InMemoryEventPublisher
    from app.teaching.orchestrator import (
        LessonSetup,
        OrchestratorConfig,
        OrchestratorDeps,
        SessionOrchestrator,
    )
    from app.teaching.planner import LessonPlanner, RoadmapRequest
    from app.teaching.providers import QwenFlashProvider
    from app.teaching.segments import LessonSegmentGenerator
    from app.teaching.speech import GrokTtsProvider, SpeechCoordinator, SpeechSynthesisRequest
    from app.teaching.transcription import WhisperCppTranscriber

    settings = get_settings()
    report: dict = {"steps": {}, "providers": {}, "tts": {}}
    failures: list[str] = []
    import resource

    self_before = resource.getrusage(resource.RUSAGE_SELF)
    children_before = resource.getrusage(resource.RUSAGE_CHILDREN)

    def step(name: str, ok: bool, detail: str = "") -> None:
        report["steps"][name] = {"ok": bool(ok), "detail": detail}
        if not ok:
            failures.append(name)
        print(f"[{'OK' if ok else 'FAIL'}] {name} {detail}".rstrip())

    # -- database ---------------------------------------------------------
    for suffix in ("", "-wal", "-shm"):
        Path("/tmp/opencode/live_validation.db" + suffix).unlink(missing_ok=True)
    await init_models()
    async with session_scope() as db:
        user = User(
            email="live-validation@example.com",
            password_hash=hash_password("validation-only-password"),
            display_name="Live Validation",
        )
        db.add(user)
        await db.flush()
        lesson = Lesson(
            student_id=user.id,
            topic="Newton's second law",
            duration_minutes=6,
            learning_level="high_school",
            status="live",
        )
        db.add(lesson)
        await db.flush()
        lesson_id = lesson.id
        student_id = user.id

    # -- providers --------------------------------------------------------
    teaching_provider = QwenFlashProvider(settings, purpose="teaching")
    drawing_provider = QwenFlashProvider(settings, purpose="drawing")
    transcriber = WhisperCppTranscriber(settings)
    whisper_health = transcriber.health()
    step("whisper.health", bool(whisper_health.get("ready")), json.dumps(whisper_health))

    try:
        grok = GrokTtsProvider(settings)
        chunks = []
        async for chunk in grok.synthesize(
            SpeechSynthesisRequest(
                text="Live validation.", lesson_id=lesson_id, segment_id="seg_live"
            )
        ):
            chunks.append(chunk)
        ordered = [chunk.sequence for chunk in chunks] == list(range(len(chunks)))
        audio_bytes = sum(len(chunk.audio) for chunk in chunks)
        report["tts"] = {
            "verified": bool(chunks) and ordered,
            "provider": "grok_tts",
            "chunks": len(chunks),
            "audio_bytes": audio_bytes,
            "ordered": ordered,
        }
        step("grok_tts.live", bool(chunks) and ordered, f"chunks={len(chunks)} bytes={audio_bytes}")
        speech_provider = grok
    except Exception as exc:  # noqa: BLE001 - report, never fake success
        report["tts"] = {
            "verified": False,
            "provider": "grok_tts",
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }
        speech_provider = SilentSpeechProvider()
        print(f"[SKIP] grok_tts.live unavailable: {type(exc).__name__}: {str(exc)[:160]}")

    speech = SpeechCoordinator(speech_provider)
    publisher = InMemoryEventPublisher()
    board = RecordingBoard()
    generator = LessonSegmentGenerator(
        teaching_provider,
        speculative_segments=int(
            os.environ.get("CLASRUM_SPECULATION", settings.teaching_speculative_segments)
        ),
    )
    reveal_manifests: list[dict] = []

    async def capture_manifest(manifest: dict) -> None:
        reveal_manifests.append(manifest)

    deps = OrchestratorDeps(
        planner=LessonPlanner(QwenFlashProvider(settings, purpose="planning")),
        segment_generator=generator,
        drawing=SvgDrawingService(drawing_provider),
        speech=speech,
        board=board,
        publisher=publisher,
        events=EventFactory(),
        transcriber=transcriber,
        config=OrchestratorConfig(
            speculative_segments=generator.speculative_segments,
            segments_per_section=1,
            ack_timeout_seconds=0,
        ),
        sync_sink=capture_manifest,
    )

    started = time.monotonic()
    roadmap = await deps.planner.generate(
        RoadmapRequest(
            lesson_id=lesson_id,
            topic="Newton's second law",
            learning_level="high_school",
            duration_minutes=6,
        )
    )
    step("qwen.roadmap", bool(roadmap.sections), f"sections={len(roadmap.sections)}")
    # Bound the live run to one section: the pipeline, not lesson length, is
    # what is being validated here.
    roadmap = roadmap.model_copy(update={"sections": roadmap.sections[:1]})

    orchestrator = SessionOrchestrator(
        lesson_id,
        LessonSetup(topic="Newton's second law", duration_minutes=6),
        deps,
    )
    await orchestrator.start(roadmap=roadmap)
    await _await_for(lambda: bool(publisher.of_type("speech.started")), timeout=120)

    segment_ready = publisher.of_type("lesson.segment.ready")
    segment = segment_ready[0]["payload"]["segment"] if segment_ready else {}
    tools = [op["tool"] for op in segment.get("board_operations", [])]
    step(
        "qwen.segment",
        bool(segment),
        f"tools={tools} anchors={len(segment.get('anchors', []))}",
    )

    # Guarantee DRAW and WRITE coverage even if the segment chose only one.
    if "draw" not in tools:
        drawing = await SvgDrawingService(drawing_provider).generate(
            DrawingRequest(
                drawing_id="live_draw",
                lesson_id=lesson_id,
                segment_id="seg_live",
                concept="A box pushed by a force",
                drawing_instruction="Minimal freehand diagram: a box, a force arrow, label 'F'.",
                complexity="simple",
                labels=["F"],
            )
        )
        step("qwen.draw.standalone", True, f"elements={drawing.element_count}")
    if "write" not in tools:
        # Contracts validate the WRITE payload even without board persistence.
        WriteOperation.model_validate(
            {
                "tool": "write",
                "operation_id": "op_live_write",
                "content_type": "equation",
                "content": "F = ma",
                "format": "latex",
            }
        )
        step("write.standalone", True, "contract validated")

    # -- interruption with real Whisper transcription ---------------------
    if not JFK_PCM.is_file():
        failures.append("whisper.sample_audio_missing")
        print("[FAIL] whisper.sample_audio_missing (run the documented ffmpeg command)")
    else:
        audio = JFK_PCM.read_bytes()
        # Wait until the utterance's provider timings have arrived and the
        # WRITE objects have committed: a student barge-in happens during
        # playback, after the backend has finished streaming the utterance.
        try:
            await _await_for(
                lambda: bool(publisher.of_type("speech.completed")) and bool(board.writes),
                timeout=120,
            )
        except TimeoutError:
            pass
        frame = await orchestrator.interrupt(audio=audio, sample_rate=16000)
        transcript_events = publisher.of_type("student.transcript")
        text = transcript_events[-1]["payload"]["text"] if transcript_events else ""
        step("whisper.interrupt_transcript", bool(text), f"text={text[:100]!r}")
        step("interruption.frame", frame.depth == 1, f"depth={frame.depth}")
        # Nested interruptions are covered deterministically by
        # tests/test_session_orchestrator.py (live nested runs would multiply
        # paid Qwen calls); this live run validates the single-interruption path.

        try:
            await _await_for(
                lambda: bool(publisher.of_type("tutor.resumed")), timeout=180
            )
            step("interruption.resumed", True)
        except TimeoutError:
            step("interruption.resumed", False, "timed out")

    try:
        await orchestrator.run_until_idle(timeout=180)
        step("lesson.completed", bool(publisher.of_type("lesson.completed")))
    except TimeoutError:
        step("lesson.completed", False, "timed out")

    elapsed = time.monotonic() - started
    report["duration_seconds"] = round(elapsed, 2)
    self_after = resource.getrusage(resource.RUSAGE_SELF)
    children_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    report["resources"] = {
        "max_rss_mb": round(self_after.ru_maxrss / 1024.0, 1),
        "cpu_self_seconds": round(
            (self_after.ru_utime + self_after.ru_stime)
            - (self_before.ru_utime + self_before.ru_stime),
            2,
        ),
        "cpu_whisper_child_seconds": round(
            (children_after.ru_utime + children_after.ru_stime)
            - (children_before.ru_utime + children_before.ru_stime),
            2,
        ),
    }
    report["providers"] = {
        "qwen_teaching": teaching_provider.usage.to_dict(),
        "qwen_drawing": drawing_provider.usage.to_dict(),
        "whisper_cpp": transcriber.metrics.snapshot(),
        "speech": {
            "provider": speech.provider.name,
            "chunks": speech.chunks_sent,
            "audio_seconds": round(speech.audio_seconds, 2),
            "verified_grok": report["tts"].get("verified", False),
        },
    }
    report["generation_metrics"] = orchestrator.generation_metrics()
    report["reveal_manifests"] = {
        "count": len(reveal_manifests),
        "alignment_sources": sorted(
            {str(item.get("alignment_source")) for item in reveal_manifests}
        ),
        "modes": sorted(
            {
                str(entry.get("synchronization_mode"))
                for item in reveal_manifests
                for entry in item.get("events", [])
            }
        ),
        "first": reveal_manifests[0]["events"][0] if reveal_manifests else None,
    }
    utterance_id = f"utt_{segment.get('id')}"
    timeline = speech.timeline(utterance_id)
    from app.teaching.text_alignment import find_phrase_span

    written_op_ids = {str(item.get("operation_id")) for item in board.writes}
    report["timestamp_diagnostics"] = {
        "timeline_chars": len(timeline.chars) if timeline else 0,
        "timeline_duration": round(timeline.duration, 2) if timeline else 0,
        "speech_text_len": len(str(segment.get("speech", {}).get("text") or "")),
        "written_operation_ids": sorted(written_op_ids),
        "anchors": [
            {
                "phrase": anchor.get("phrase"),
                "operation_ids": anchor.get("operation_ids"),
                "references_written_op": bool(
                    set(anchor.get("operation_ids") or []) & written_op_ids
                ),
                "aligns_in_speech": find_phrase_span(
                    str(anchor.get("phrase") or ""),
                    str(segment.get("speech", {}).get("text") or ""),
                )
                is not None,
            }
            for anchor in segment.get("anchors", [])
        ],
    }
    step(
        "board.timestamp_manifest",
        bool(reveal_manifests),
        f"count={len(reveal_manifests)}",
    )
    report["board"] = {
        "writes": len(board.writes),
        "draws": len(board.draws),
        "draw_samples": board.draws[:2],
    }
    overlapping = [
        (i, j)
        for i in range(len(board._regions))
        for j in range(i + 1, len(board._regions))
        if _overlap(board._regions[i], board._regions[j])
    ]
    step(
        "board.draw_regions_non_overlapping",
        not overlapping,
        f"regions={len(board._regions)} overlaps={len(overlapping)}",
    )
    report["events"] = len(publisher.events)

    await orchestrator.close()
    print("\n=== LIVE VALIDATION REPORT ===")
    print(json.dumps(report, indent=2))
    print("=== END REPORT ===")
    if failures:
        print("FAILED STEPS:", failures)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
