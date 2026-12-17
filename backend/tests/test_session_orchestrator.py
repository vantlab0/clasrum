"""Session Orchestrator: concurrency, interruption stack, ack and recovery."""
from __future__ import annotations

import asyncio

import pytest

from app.teaching.contracts import BoardAcknowledgement, BoardContext, LessonRoadmap
from app.teaching.drawing import SvgDrawingService
from app.teaching.events import EventFactory, InMemoryEventPublisher
from app.teaching.orchestrator import (
    LessonSetup,
    OrchestratorConfig,
    OrchestratorDeps,
    SessionOrchestrator,
)
from app.teaching.planner import LessonPlanner
from app.teaching.providers import (
    MockTeachingModelProvider,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    ProviderUnavailable,
)
from app.teaching.segments import LessonSegmentGenerator
from app.teaching.session_board import BoardRef
from app.teaching.speech import (
    MockSpeechProvider,
    SpeechChunk,
    SpeechCoordinator,
)

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="100" y="100" width="200" height="120" fill="#2979FF"/>'
    '<text x="110" y="90" font-size="20" fill="#FFD740">Force</text>'
    "</svg>"
)


def _roadmap(sections: int = 1) -> LessonRoadmap:
    return LessonRoadmap.model_validate(
        {
            "id": "roadmap_1",
            "lesson_id": "lesson_1",
            "topic": "Newton's laws",
            "sections": [
                {"id": f"s{index + 1}", "title": f"Section {index + 1}"}
                for index in range(sections)
            ],
        }
    )


def _segment_raw(
    *,
    speech: str = "Imagine pushing a box across the floor.",
    policy: str = "speech_and_required_board_ops",
    operations: list[dict] | None = None,
    anchors: list[dict] | None = None,
) -> dict:
    return {
        "teaching_goal": "Explain the concept",
        "speech": {"text": speech, "language": "en"},
        "board_operations": operations
        if operations is not None
        else [
            {
                "tool": "write",
                "operation_id": "op1",
                "content_type": "heading",
                "content": "Newton's Second Law",
            }
        ],
        "anchors": anchors or [],
        "completion_policy": policy,
    }


DRAW_OP = {
    "tool": "draw",
    "operation_id": "op_draw",
    "concept": "A box pushed horizontally",
    "drawing_instruction": "Box with an applied-force arrow.",
    "labels": ["Applied force"],
}


class FakeBoard:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []
        self.draws: list[tuple[str, str, dict | None]] = []
        self.write_gate: asyncio.Event | None = None
        self._sequence = 0

    async def board_context(self) -> BoardContext:
        return BoardContext()

    async def board_summary(self) -> list[dict]:
        return []

    def _next(self) -> BoardRef:
        self._sequence += 1
        return BoardRef(
            event_id=f"evt_{self._sequence}",
            element_id=f"el_{self._sequence}",
            sequence=self._sequence,
        )

    async def write(self, operation, segment, sync=None) -> BoardRef:
        if self.write_gate is not None:
            await self.write_gate.wait()
        self.writes.append((operation.operation_id, segment.id))
        return self._next()

    async def draw(self, result, operation, segment, region=None) -> BoardRef:
        self.draws.append((operation.operation_id, segment.id, region))
        return self._next()


class GatedDrawingProvider:
    name = "gated"
    model = "gated"

    def __init__(self, gate: asyncio.Event) -> None:
        self.gate = gate
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        await self.gate.wait()
        return ModelResponse(
            content={},
            raw_text=VALID_SVG,
            provider=self.name,
            model=self.model,
            usage=ModelUsage(requests=1),
        )


class BlockingSpeechProvider:
    """Blocks the first utterance's second chunk until released."""

    name = "blocking"

    def __init__(self, block_utterances: int = 1) -> None:
        self.block_utterances = block_utterances
        self.calls = 0
        self.release = asyncio.Event()

    async def synthesize(self, request):
        self.calls += 1
        for sequence in range(2):
            if self.calls <= self.block_utterances and sequence == 1:
                await self.release.wait()
            yield SpeechChunk(
                utterance_id=request.utterance_id,
                segment_id=request.segment_id,
                sequence=sequence,
                audio=b"\x00\x00" * 100,
                sample_rate=request.sample_rate,
            )


class TimedSpeechProvider:
    """Yields one chunk carrying real-shaped per-character timings."""

    name = "timed"

    def __init__(self, text: str) -> None:
        self.text = text

    async def synthesize(self, request):
        chars = tuple(self.text)
        times = tuple((round(i * 0.1, 3), round(i * 0.1 + 0.08, 3)) for i in range(len(chars)))
        yield SpeechChunk(
            utterance_id=request.utterance_id,
            segment_id=request.segment_id,
            sequence=0,
            audio=b"\x00\x00" * 100,
            sample_rate=24000,
            graph_chars=chars,
            graph_times=times,
            audio_duration=round(len(chars) * 0.1, 3),
        )


class LateTimedSpeechProvider:
    """Blocks before delivering timings, so an interruption can cancel them."""

    name = "late_timed"

    def __init__(self, text: str) -> None:
        self.text = text
        self.release = asyncio.Event()

    async def synthesize(self, request):
        yield SpeechChunk(
            utterance_id=request.utterance_id,
            segment_id=request.segment_id,
            sequence=0,
            audio=b"\x00\x00" * 100,
            sample_rate=24000,
        )
        await self.release.wait()
        chars = tuple(self.text)
        times = tuple((round(i * 0.1, 3), round(i * 0.1 + 0.08, 3)) for i in range(len(chars)))
        yield SpeechChunk(
            utterance_id=request.utterance_id,
            segment_id=request.segment_id,
            sequence=1,
            audio=b"\x00\x00" * 100,
            sample_rate=24000,
            graph_chars=chars,
            graph_times=times,
            audio_duration=round(len(chars) * 0.1, 3),
        )


class GatedTranscriber:
    """Slow local transcription: holds the answer until the gate opens."""

    name = "gated_whisper"

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.requests = 0

    async def transcribe(self, request):
        from app.teaching.transcription import TranscriptionResult

        self.requests += 1
        await self.gate.wait()
        return TranscriptionResult(
            text="What is mass?",
            language="en",
            turn_id=request.turn_id,
            provider=self.name,
        )


def _make(
    *,
    segment_items: list,
    drawing_items: list | None = None,
    drawing_provider=None,
    speech=None,
    transcriber=None,
    sync_sink=None,
    config: OrchestratorConfig | None = None,
    publisher: InMemoryEventPublisher | None = None,
):
    board = FakeBoard()
    publisher = publisher or InMemoryEventPublisher()
    resolved_config = config or OrchestratorConfig(
        speculative_segments=0,
        segments_per_section=1,
        ack_timeout_seconds=0,
    )
    generator = LessonSegmentGenerator(
        MockTeachingModelProvider(segment_items),
        speculative_segments=resolved_config.speculative_segments,
    )
    if drawing_provider is None:
        drawing_provider = (
            GatedDrawingProvider(drawing_items[0])  # type: ignore[index]
            if drawing_items and isinstance(drawing_items[0], asyncio.Event)
            else MockTeachingModelProvider(drawing_items or [])
        )
    deps = OrchestratorDeps(
        planner=LessonPlanner(MockTeachingModelProvider()),
        segment_generator=generator,
        drawing=SvgDrawingService(drawing_provider, max_correction_attempts=0),
        speech=SpeechCoordinator(speech or MockSpeechProvider(chunk_count=2)),
        board=board,
        publisher=publisher,
        events=EventFactory(),
        transcriber=transcriber,
        sync_sink=sync_sink,
        config=resolved_config,
    )
    return (
        SessionOrchestrator("lesson_1", LessonSetup(topic="Newton's laws"), deps),
        board,
        publisher,
    )


async def _wait_for(predicate, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not reached before timeout")


@pytest.mark.asyncio
async def test_speculative_segment_is_reused_without_a_second_model_call():
    orchestrator, _board, publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(speech="First idea."),
                "speculative_segments": [_segment_raw(speech="Second idea.")],
            }
        ],
        config=OrchestratorConfig(
            speculative_segments=1, segments_per_section=2, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await orchestrator.run_until_idle()
    metrics = orchestrator.generation_metrics()
    assert metrics["requests"] == 1
    assert metrics["segments_generated"] == 1
    assert metrics["speculative_generated"] == 1
    assert metrics["speculative_used"] == 1
    assert metrics["speculative_discarded"] == 0
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_drawing_never_blocks_speech():
    gate = asyncio.Event()
    orchestrator, board, publisher = _make(
        segment_items=[{"segment": _segment_raw(operations=[DRAW_OP]), "speculative_segments": []}],
        drawing_items=[gate],
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.completed")))
    assert publisher.of_type("board.svg.ready") == []
    gate.set()
    await orchestrator.run_until_idle()
    assert publisher.of_type("board.svg.ready")
    assert board.draws
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_late_illustration_is_still_delivered_after_speech_advance():
    gate = asyncio.Event()
    orchestrator, _board, publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(
                    operations=[DRAW_OP], policy="speech_only"
                ),
                "speculative_segments": [],
            }
        ],
        drawing_items=[gate],
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("lesson.completed")))
    assert publisher.of_type("board.svg.ready") == []
    gate.set()
    await orchestrator.run_until_idle()
    types = [event["event_type"] for event in publisher.events]
    assert "board.svg.ready" in types
    assert types.index("board.svg.ready") > types.index("lesson.completed")


@pytest.mark.asyncio
async def test_drawing_failure_does_not_block_speech_or_lesson():
    orchestrator, _board, publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(operations=[DRAW_OP]),
                "speculative_segments": [],
            }
        ],
        drawing_provider=MockTeachingModelProvider([ProviderUnavailable("drawing down")]),
    )
    await orchestrator.start(roadmap=_roadmap())
    await orchestrator.run_until_idle(timeout=15.0)
    assert publisher.of_type("speech.completed")
    failed = publisher.of_type("board.operation.failed")
    assert failed and failed[0]["payload"]["retryable"] is True
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_interrupt_stops_speech_preserves_board_and_resumes_lesson():
    speech = BlockingSpeechProvider(block_utterances=1)
    orchestrator, board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="A long explanation about forces."), "speculative_segments": []},
            {"answer": "Because force equals mass times acceleration.", "requires_board_action": False},
            {"segment": _segment_raw(speech="Now let's continue with the next idea."), "speculative_segments": []},
        ],
        speech=speech,
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    await _wait_for(lambda: bool(board.writes))
    frame = await orchestrator.interrupt(question="Why does mass matter?")
    assert frame.depth == 1
    assert publisher.of_type("speech.cancelled")
    assert publisher.of_type("tutor.interrupted")
    assert board.writes  # completed write is preserved
    await _wait_for(lambda: bool(publisher.of_type("tutor.resumed")))
    await orchestrator.run_until_idle(timeout=15.0)
    assert orchestrator.interruption_stack == []
    assert publisher.of_type("lesson.completed")
    sequences = [event["sequence"] for event in publisher.events]
    assert sequences == sorted(sequences)


@pytest.mark.asyncio
async def test_nested_interruption_preserves_outer_question_and_cursor():
    speech = BlockingSpeechProvider(block_utterances=99)
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="First teaching point."), "speculative_segments": []},
            {"answer": "Answer one.", "requires_board_action": False},
            {"answer": "Answer two.", "requires_board_action": False},
        ],
        speech=speech,
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=5, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    first = await orchestrator.interrupt(question="Question one?")
    await _wait_for(lambda: bool(publisher.of_type("tutor.answer.started")))
    second = await orchestrator.interrupt(question="Question two?")
    assert second.depth == 2
    assert [frame.question for frame in orchestrator.interruption_stack] == [
        "Question one?",
        "Question two?",
    ]
    assert orchestrator.interruption_stack[0].cursor == first.cursor
    await orchestrator.close()


@pytest.mark.asyncio
async def test_audio_interruption_transcribes_locally_answers_and_resumes(tmp_path):
    from app.config import Settings
    from app.teaching.transcription import WhisperCppTranscriber

    binary = tmp_path / "fake-whisper"
    binary.write_text("#!/usr/bin/env python3\nprint('Why does mass matter?')\n")
    binary.chmod(0o755)
    model = tmp_path / "ggml-base.en.bin"
    model.write_bytes(b"fake")
    transcriber = WhisperCppTranscriber(
        Settings(
            database_url="sqlite+aiosqlite:///./unit.db",
            whisper_binary=str(binary),
            whisper_model_path=str(model),
            whisper_timeout_seconds=5.0,
        )
    )
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="First teaching point."), "speculative_segments": []},
            {"answer": "Because inertia depends on mass.", "requires_board_action": False},
            {"segment": _segment_raw(speech="Let's continue."), "speculative_segments": []},
        ],
        speech=BlockingSpeechProvider(block_utterances=1),
        transcriber=transcriber,
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    frame = await orchestrator.interrupt(audio=b"\x00\x00" * 1600, sample_rate=16000)
    assert frame.question == "Why does mass matter?"
    await _wait_for(lambda: bool(publisher.of_type("tutor.resumed")))
    await orchestrator.run_until_idle(timeout=15.0)
    transcript = publisher.of_type("student.transcript")
    assert transcript and transcript[0]["payload"]["text"] == "Why does mass matter?"
    assert publisher.of_type("tutor.answer.started")
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_speculation_runs_only_while_board_is_busy_and_is_reused():
    orchestrator, board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="First idea."), "speculative_segments": []},
            {"segment": _segment_raw(speech="Second idea."), "speculative_segments": []},
        ],
        config=OrchestratorConfig(
            speculative_segments=1, segments_per_section=2, ack_timeout_seconds=0
        ),
    )
    board.write_gate = asyncio.Event()
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(orchestrator.queued_segments), timeout=5)
    metrics = orchestrator.generation_metrics()
    assert metrics["speculation_attempts"] == 1
    assert metrics["speculation_generated"] == 1
    board.write_gate.set()
    await orchestrator.run_until_idle()
    metrics = orchestrator.generation_metrics()
    assert metrics["speculation_hits"] == 1
    assert metrics["speculation_discards"] == 0
    # one generation for the current segment + one speculation; the second
    # segment came from the speculative queue.
    assert metrics["requests"] == 2
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_provider_timestamps_emit_reveal_manifest():
    text = "Newton's second law says force equals mass times acceleration."
    manifests: list[dict] = []

    async def sink(manifest: dict) -> None:
        manifests.append(manifest)

    orchestrator, _board, _publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(
                    speech=text,
                    anchors=[
                        {
                            "anchor_id": "a1",
                            "phrase": "force equals mass",
                            "operation_ids": ["op1"],
                        }
                    ],
                ),
                "speculative_segments": [],
            }
        ],
        speech=TimedSpeechProvider(text),
        sync_sink=sink,
    )
    await orchestrator.start(roadmap=_roadmap())
    await orchestrator.run_until_idle()
    assert manifests, "expected a provider-timestamp reveal manifest"
    manifest = manifests[0]
    assert manifest["alignment_source"] == "grok_tts_timestamps"
    assert manifest["response_id"].startswith("utt_")
    entry = manifest["events"][0]
    assert entry["event_id"] == "evt_1"
    assert entry["synchronization_mode"] == "provider_timestamps"
    assert entry["confidence"] == "high"
    assert entry["reveal_sample"] == int(round(entry["segment_start_sample"]))
    assert entry["reveal_sample"] > 0
    assert entry["segment_end_sample"] >= entry["reveal_sample"]


@pytest.mark.asyncio
async def test_text_reveal_falls_back_without_provider_timestamps():
    manifests: list[dict] = []

    async def sink(manifest: dict) -> None:
        manifests.append(manifest)

    orchestrator, _board, _publisher = _make(
        segment_items=[{"segment": _segment_raw(), "speculative_segments": []}],
        sync_sink=sink,
    )
    await orchestrator.start(roadmap=_roadmap())
    await orchestrator.run_until_idle()
    assert len(manifests) == 1
    manifest = manifests[0]
    assert manifest["alignment_source"] == "deterministic_fallback"
    entry = manifest["events"][0]
    assert entry["synchronization_mode"] == "sequential_fallback"
    assert entry["confidence"] == "low"
    assert 0 <= entry["reveal_sample"] <= manifest["total_samples"]


@pytest.mark.asyncio
async def test_provider_timestamps_sync_text_even_without_model_anchors():
    text = "Imagine pushing a box across the floor with a steady force."
    manifests: list[dict] = []

    async def sink(manifest: dict) -> None:
        manifests.append(manifest)

    orchestrator, _board, _publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(speech=text),
                "speculative_segments": [],
            }
        ],
        speech=TimedSpeechProvider(text),
        sync_sink=sink,
    )
    await orchestrator.start(roadmap=_roadmap())
    await orchestrator.run_until_idle()
    assert len(manifests) == 1
    assert manifests[0]["alignment_source"] == "grok_tts_timestamps"
    assert manifests[0]["events"][0]["synchronization_mode"] == "provider_timestamps"


@pytest.mark.asyncio
async def test_interruption_prevents_stale_reveal_manifest():
    text = "Mass matters when the force changes."
    provider = LateTimedSpeechProvider(text)
    manifests: list[dict] = []

    async def sink(manifest: dict) -> None:
        manifests.append(manifest)

    orchestrator, _board, publisher = _make(
        segment_items=[
            {
                "segment": _segment_raw(
                    speech=text,
                    anchors=[
                        {"anchor_id": "a1", "phrase": "Mass matters", "operation_ids": ["op1"]}
                    ],
                ),
                "speculative_segments": [],
            },
            {"segment": _segment_raw(speech="Answer."), "speculative_segments": []},
            {"segment": _segment_raw(speech="Continue."), "speculative_segments": []},
        ],
        speech=provider,
        sync_sink=sink,
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    await orchestrator.interrupt(question="Why?")
    provider.release.set()
    await orchestrator.run_until_idle(timeout=15.0)
    assert manifests == []


@pytest.mark.asyncio
async def test_slow_transcription_keeps_tutor_silent_but_session_responsive():
    transcriber = GatedTranscriber()
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="A long explanation."), "speculative_segments": []},
            {"answer": "Mass measures inertia.", "requires_board_action": False},
            {"segment": _segment_raw(speech="Continuing."), "speculative_segments": []},
        ],
        speech=BlockingSpeechProvider(block_utterances=1),
        transcriber=transcriber,
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    turn = asyncio.create_task(
        orchestrator.interrupt(audio=b"\x00\x00" * 1600, sample_rate=16000)
    )
    await _wait_for(lambda: transcriber.requests == 1)
    # Playback was stopped before Whisper started, and no answer is fabricated
    # while the local transcription is still running.
    assert publisher.of_type("speech.cancelled")
    assert publisher.of_type("tutor.interrupted") == []
    assert publisher.of_type("tutor.answer.started") == []
    transcriber.gate.set()
    await turn
    await _wait_for(lambda: bool(publisher.of_type("tutor.resumed")))
    await orchestrator.run_until_idle(timeout=15.0)
    assert publisher.of_type("student.transcript")[0]["payload"]["text"] == "What is mass?"
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_fast_answer_speaks_before_any_board_followup():
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="Teaching point."), "speculative_segments": []},
            {"answer": "Mass measures inertia.", "requires_board_action": False},
            {"segment": _segment_raw(speech="Continuing."), "speculative_segments": []},
        ],
        speech=BlockingSpeechProvider(block_utterances=1),
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    await orchestrator.interrupt(question="What is mass?")
    await _wait_for(lambda: bool(publisher.of_type("tutor.resumed")))
    await orchestrator.run_until_idle(timeout=15.0)
    answers = publisher.of_type("tutor.answer.started")
    assert len(answers) == 1
    assert answers[0]["payload"]["requires_board_action"] is False
    assert answers[0]["payload"]["fast_answer"] is True
    assert orchestrator.generation_metrics()["board_followups"] == 0
    assert publisher.of_type("lesson.completed")


@pytest.mark.asyncio
async def test_board_followup_runs_after_fast_answer_when_required():
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(speech="Teaching point."), "speculative_segments": []},
            {
                "answer": "Let me put that on the board.",
                "requires_board_action": True,
                "board_request": "Write F = ma with labels.",
            },
            {"segment": _segment_raw(speech="Here is the formula."), "speculative_segments": []},
            {"segment": _segment_raw(speech="Continuing."), "speculative_segments": []},
        ],
        speech=BlockingSpeechProvider(block_utterances=1),
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("speech.started")))
    await orchestrator.interrupt(question="Why does F equal ma?")
    await _wait_for(lambda: len(publisher.of_type("tutor.answer.started")) >= 2)
    answers = publisher.of_type("tutor.answer.started")
    assert answers[0]["payload"]["fast_answer"] is True
    assert answers[0]["payload"]["requires_board_action"] is True
    assert answers[1]["payload"]["fast_answer"] is False
    assert answers[1]["payload"]["requires_board_action"] is True
    await _wait_for(lambda: bool(publisher.of_type("tutor.resumed")))
    await orchestrator.run_until_idle(timeout=15.0)
    assert orchestrator.generation_metrics()["board_followups"] == 1


@pytest.mark.asyncio
async def test_board_acknowledgement_resolves_operation():
    orchestrator, _board, publisher = _make(
        segment_items=[{"segment": _segment_raw(), "speculative_segments": []}],
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=5
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(orchestrator.awaiting_ack_operation_ids))
    op_id = orchestrator.awaiting_ack_operation_ids[0]
    ack = BoardAcknowledgement(
        operation_id=op_id, event_id="evt_1", sequence=1, status="rendered"
    )
    assert orchestrator.handle_board_ack(ack) is True
    assert orchestrator.handle_board_ack(ack) is False  # duplicate is harmless
    await orchestrator.run_until_idle()
    completed = publisher.of_type("board.operation.completed")
    assert completed and completed[0]["payload"]["acknowledged"] is True


@pytest.mark.asyncio
async def test_snapshot_and_recovery_continue_from_cursor():
    orchestrator, _board, publisher = _make(
        segment_items=[
            {"segment": _segment_raw(), "speculative_segments": []},
            {"segment": _segment_raw(), "speculative_segments": []},
        ],
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=5, ack_timeout_seconds=0
        ),
    )
    await orchestrator.start(roadmap=_roadmap())
    await _wait_for(lambda: bool(publisher.of_type("lesson.segment.started")))
    snapshot = orchestrator.snapshot()
    await orchestrator.close()

    # New deps for the recovered process: the cursor is restored, then the
    # lesson continues and completes (one section, one segment per section).
    recovered, _board2, publisher2 = _make(
        segment_items=[{"segment": _segment_raw(), "speculative_segments": []}],
        config=OrchestratorConfig(
            speculative_segments=0, segments_per_section=1, ack_timeout_seconds=0
        ),
    )
    restored = SessionOrchestrator.from_snapshot(snapshot, LessonSetup(topic="Newton's laws"), recovered.deps)
    assert restored.cursor.segment_sequence == snapshot["cursor"]["segment_sequence"]
    assert restored.roadmap is not None and restored.roadmap.id == "roadmap_1"
    await restored.recover()
    await restored.run_until_idle()
    assert publisher2.of_type("session.recovering")
    assert publisher2.of_type("session.restored")
    assert publisher2.of_type("lesson.completed")
