"""Speech-synchronized blackboard reveal: pure logic + registry tagging."""
from __future__ import annotations

import json

import pytest

from app.board.registry import ToolRegistry
from app.board.service import BoardService
from app.db.models import Lesson, User
from app.db.session import session_scope
from app.realtime.board_sync import (
    MODE_PHRASE_ANCHOR,
    MODE_SEQUENTIAL_FALLBACK,
    ResponseBoardSync,
    ResponseBoardSyncRegistry,
    derive_anchor_phrase,
    estimate_reveal_sample,
    find_phrase_word_index,
    normalize_to_words,
    pcm16_samples_from_b64,
)

TRANSCRIPT = (
    "Today we study photosynthesis. Photosynthesis is the process by which "
    "green plants manufacture their food using sunlight."
)


# ---------------------------------------------------------------------------
# anchor derivation
# ---------------------------------------------------------------------------

def test_explicit_anchor_wins() -> None:
    assert (
        derive_anchor_phrase("write_text", {"text": "Gravity"}, explicit="we now study gravity")
        == "we now study gravity"
    )


def test_heading_anchor_is_heading_text() -> None:
    assert derive_anchor_phrase("write_heading", {"text": "Photosynthesis"}) == "Photosynthesis"
    assert (
        derive_anchor_phrase("write_text", {"text": "The Water Cycle", "heading_level": 2})
        == "The Water Cycle"
    )


def test_definition_anchor_is_term() -> None:
    payload = {"term": "Photosynthesis", "text": "the process by which plants…"}
    assert derive_anchor_phrase("write_definition", payload) == "Photosynthesis"


def test_paragraph_anchor_skips_leading_stopwords() -> None:
    anchor = derive_anchor_phrase(
        "write_text", {"text": "The mitochondria is the powerhouse of the cell."}
    )
    assert anchor == "mitochondria is the powerhouse"


def test_bullet_list_anchor_is_first_item() -> None:
    anchor = derive_anchor_phrase(
        "write_bullet_list", {"items": ["Uses sunlight", "Makes food"]}
    )
    assert anchor == "Uses sunlight"


def test_empty_payload_has_no_anchor() -> None:
    assert derive_anchor_phrase("write_text", {}) is None
    assert derive_anchor_phrase("write_text", None, explicit="  ") is None


# ---------------------------------------------------------------------------
# anchor resolution + reveal estimation
# ---------------------------------------------------------------------------

def test_find_phrase_word_index_first_occurrence() -> None:
    words = normalize_to_words(TRANSCRIPT)
    assert find_phrase_word_index(words, "photosynthesis") == 3
    assert find_phrase_word_index(words, "Photosynthesis is the process") == 4
    assert find_phrase_word_index(words, "using sunlight") == len(words) - 2


def test_normalize_number_words_match_spoken_forms() -> None:
    # Digits on the board must match the same quantities spoken aloud.
    assert normalize_to_words("Total fare for 3 miles") == normalize_to_words(
        "total fare for three miles"
    )
    assert normalize_to_words("y = 2.5(4) + 3") == normalize_to_words(
        "y two point five four three"
    )
    assert normalize_to_words("negative 4") == normalize_to_words("-4")
    assert find_phrase_word_index(
        normalize_to_words("the total fare for three miles is seventeen"),
        "total fare for 3 miles",
    ) == 1


def test_find_phrase_word_index_missing_and_punctuation() -> None:
    words = normalize_to_words("Plants use SUNLIGHT, mostly.")
    assert find_phrase_word_index(words, "sunlight") == 2
    assert find_phrase_word_index(words, "gravity") is None
    assert find_phrase_word_index(words, "") is None
    assert find_phrase_word_index(words, None) is None


def test_estimate_reveal_sample_proportional() -> None:
    sample, mode = estimate_reveal_sample(5, 20, 48000)
    assert mode == MODE_PHRASE_ANCHOR
    assert sample == 12000
    sample, mode = estimate_reveal_sample(0, 20, 48000)
    assert sample == 0 and mode == MODE_PHRASE_ANCHOR


def test_estimate_reveal_sample_fallback_and_no_audio() -> None:
    sample, mode = estimate_reveal_sample(None, 20, 48000, fallback_ordinal=0, fallback_count=2)
    assert mode == MODE_SEQUENTIAL_FALLBACK
    assert sample == 16000  # (0+1)/(2+1) of the response
    sample, mode = estimate_reveal_sample(None, 20, 0, fallback_ordinal=0, fallback_count=2)
    assert sample is None and mode == MODE_SEQUENTIAL_FALLBACK


def test_pcm16_samples_from_b64() -> None:
    assert pcm16_samples_from_b64("AAAA") == 1  # 3 bytes -> padding-free? guarded below
    import base64

    raw = base64.b64encode(b"\x01\x00" * 1200).decode()
    assert pcm16_samples_from_b64(raw) == 1200
    assert pcm16_samples_from_b64("") == 0
    assert pcm16_samples_from_b64(None) == 0


# ---------------------------------------------------------------------------
# per-response tracker -> manifest
# ---------------------------------------------------------------------------

def test_tracker_manifest_resolves_anchors_in_order() -> None:
    tracker = ResponseBoardSync("r1")
    # Interleaved generation: audio chunks and transcript deltas arrive in
    # spoken order, so marks land in the segment each word was generated in.
    tracker.add_audio_samples(12000)
    tracker.add_transcript_delta("Today we study photosynthesis. ")
    tracker.add_audio_samples(24000)  # long explanation segment (pause)
    tracker.add_transcript_delta("Photosynthesis is the process by which green plants manufacture their food ")
    tracker.add_audio_samples(12000)
    tracker.add_transcript_delta("using sunlight.")
    tracker.set_transcript_done(TRANSCRIPT)
    tracker.register_event({"event_id": "e1", "sequence": 1, "anchor_phrase": "study photosynthesis"})
    tracker.register_event({"event_id": "e2", "sequence": 2, "anchor_phrase": "using sunlight"})
    manifest = tracker.build_manifest()
    assert manifest["response_id"] == "r1"
    assert manifest["total_samples"] == 48000
    assert manifest["total_words"] == len(normalize_to_words(TRANSCRIPT))
    assert manifest["alignment_source"] == "causal_delta_interleave"
    entries = manifest["events"]
    assert [e["anchor_word_index"] for e in entries] == [2, len(normalize_to_words(TRANSCRIPT)) - 2]
    assert all(e["synchronization_mode"] == "causal_segment" for e in entries)
    assert all(e["confidence"] == "high" for e in entries)
    # Within-segment interpolation: e1's anchor word (index 2 of 4) sits at
    # the end of its slot in the first segment [0, 12000] -> 9000, not the
    # shared segment start 0. e2's segment is [36000, 48000] (after the
    # long explanation segment) and "using" is its first of 2 words ->
    # 42000. Measured segments, not uniform word fractions.
    assert entries[0]["reveal_sample"] == 9000
    assert entries[1]["reveal_sample"] == 42000
    assert entries[0]["reveal_sample"] < entries[1]["reveal_sample"]
    assert all(0 <= e["reveal_sample"] <= 48000 for e in entries)


def test_tracker_manifest_missing_transcript_uses_sequential_fallback() -> None:
    tracker = ResponseBoardSync("r1")
    tracker.add_audio_samples(48000)
    tracker.register_event({"event_id": "e1", "sequence": 1, "anchor_phrase": "Gravity"})
    tracker.register_event({"event_id": "e2", "sequence": 2, "anchor_phrase": None})
    entries = tracker.build_manifest()["events"]
    assert [e["synchronization_mode"] for e in entries] == [
        MODE_SEQUENTIAL_FALLBACK,
        MODE_SEQUENTIAL_FALLBACK,
    ]
    assert entries[0]["reveal_sample"] < entries[1]["reveal_sample"]


def test_tracker_deltas_and_done_preference() -> None:
    tracker = ResponseBoardSync("r1")
    tracker.add_transcript_delta("Today we")
    tracker.add_transcript_delta("study photosynthesis.")
    assert "photosynthesis" in tracker.effective_transcript()
    tracker.set_transcript_done(TRANSCRIPT)
    assert tracker.effective_transcript() == TRANSCRIPT


def test_tracker_repeated_anchor_resolves_to_next_occurrence() -> None:
    tracker = ResponseBoardSync("r1")
    tracker.add_audio_samples(12000)
    tracker.add_transcript_delta("Today photosynthesis is mentioned. ")
    tracker.add_audio_samples(12000)
    tracker.add_transcript_delta("Photosynthesis is the process.")
    tracker.set_transcript_done(
        "Today photosynthesis is mentioned. Photosynthesis is the process."
    )
    tracker.register_event({"event_id": "e1", "sequence": 1, "anchor_phrase": "photosynthesis is mentioned"})
    tracker.register_event({"event_id": "e2", "sequence": 2, "anchor_phrase": "photosynthesis is the process"})
    entries = tracker.build_manifest()["events"]
    assert [e["anchor_word_index"] for e in entries] == [1, 4]
    # Within-segment slots: anchor word 1 of 4 in [0, 12000] -> 6000;
    # definition anchor is word 0 of 4 in [12000, 24000] -> 15000.
    assert entries[0]["reveal_sample"] == 6000
    assert entries[1]["reveal_sample"] == 15000


def test_tracker_all_text_before_audio_is_not_causal() -> None:
    # Transcript dumped before any audio arrives carries no timing: marks
    # must not be trusted as alignment (would reveal everything at 0).
    tracker = ResponseBoardSync("r1")
    tracker.add_transcript_delta(TRANSCRIPT)
    tracker.add_audio_samples(48000)
    tracker.set_transcript_done(TRANSCRIPT)
    tracker.register_event({"event_id": "e1", "sequence": 1, "anchor_phrase": "using sunlight"})
    entry = tracker.build_manifest()["events"][0]
    # Marks are untrusted, so placement falls back to a proportional
    # estimate at the found anchor word (phrase_anchor mode) — but never
    # above low confidence: the client treats low-confidence first events
    # as write-before-speak rather than waiting on the guess.
    assert entry["synchronization_mode"] == MODE_PHRASE_ANCHOR
    assert entry["confidence"] == "low"


def test_tracker_register_event_dedupes() -> None:
    tracker = ResponseBoardSync("r1")
    assert tracker.register_event({"event_id": "e1", "sequence": 1}) is True
    assert tracker.register_event({"event_id": "e1", "sequence": 1}) is False
    assert len(tracker.events) == 1


def test_registry_adopts_orphans_into_speaking_response() -> None:
    registry = ResponseBoardSyncRegistry()
    orphan = registry.get_or_create("tool-only")
    orphan.register_event({"event_id": "e1", "sequence": 1, "anchor_phrase": "welcome"})
    speaker = registry.get_or_create("speech")
    assert speaker.audio_samples == 0
    speaker.add_audio_samples(24000)
    speaker.add_transcript_delta("Welcome to ")
    speaker.add_audio_samples(24000)
    speaker.add_transcript_delta("matrices today")
    speaker.set_transcript_done("Welcome to matrices today")
    adopted = registry.adopt_orphans_into("speech")
    assert adopted == ["tool-only"]
    assert registry.get("tool-only") is None
    manifest = registry.get("speech").build_manifest()
    assert manifest["response_id"] == "speech"
    assert manifest["events"][0]["anchor_word_index"] == 0
    # Causal segment: "Welcome" is word 0 of 2 in the first segment
    # [0, 24000] -> end of its slot == 12000.
    assert manifest["events"][0]["reveal_sample"] == 12000
    assert manifest["events"][0]["synchronization_mode"] == "causal_segment"
    # A tracker that already spoke (flushed) is never adopted away.
    flushed = registry.get_or_create("done-resp")
    flushed.register_event({"event_id": "e2", "sequence": 2})
    flushed.flushed = True
    assert registry.adopt_orphans_into("speech") == []
    assert registry.get("done-resp") is not None


def test_registry_is_bounded() -> None:
    registry = ResponseBoardSyncRegistry(max_responses=2)
    registry.get_or_create("a").flushed = True
    registry.get_or_create("b")
    registry.get_or_create("c")  # evicts oldest non-flushed ("b")
    assert registry.get("a") is not None
    assert registry.get("c") is not None
    assert len(registry) == 2


# ---------------------------------------------------------------------------
# registry tagging (real DB + capturing publisher)
# ---------------------------------------------------------------------------


class _CapturePublisher:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish_board_event(self, lesson_id: str, event: dict) -> None:
        self.events.append(event)


async def _create_lesson() -> str:
    async with session_scope() as db:
        user = await db.get(User, "student-1")
        if user is None:
            user = User(
                id="student-1",
                email="student-1@example.com",
                password_hash="x",
                display_name="Student 1",
            )
            db.add(user)
            await db.flush()
        lesson = Lesson(
            student_id=user.id,
            topic="Photosynthesis",
            subject="Biology",
            learning_level="beginner",
            duration_minutes=20,
            status="live",
        )
        db.add(lesson)
        await db.flush()
        return lesson.id


@pytest.mark.asyncio
async def test_write_on_board_tags_sync_envelope_with_response_and_anchor() -> None:
    lesson_id = await _create_lesson()
    publisher = _CapturePublisher()
    registry = ToolRegistry(board=BoardService(publisher=publisher))
    async with session_scope() as db:
        result = await registry.execute_structured(
            db,
            lesson_id,
            "write_on_board",
            json.dumps(
                {
                    "text": "Photosynthesis",
                    "style": "h2",
                    "anchor_phrase": "study photosynthesis",
                }
            ),
            response_id="resp-42",
        )
    assert result["ok"] is True
    assert len(publisher.events) == 1
    event = publisher.events[0]
    sync = event["sync"]
    assert sync["response_id"] == "resp-42"
    assert sync["anchor_phrase"] == "study photosynthesis"
    assert sync["synchronization_mode"] == MODE_PHRASE_ANCHOR
    assert sync["event_id"] == event["event_id"]
    assert sync["event_sequence"] == event["sequence"]
    # Sync metadata is live-envelope only: it must not persist into payloads
    # (replay/snapshot history reveals immediately by design).
    assert "_sync" not in event["payload"]
    assert "sync" not in event["payload"]


@pytest.mark.asyncio
async def test_write_on_board_without_anchor_derives_one() -> None:
    lesson_id = await _create_lesson()
    publisher = _CapturePublisher()
    registry = ToolRegistry(board=BoardService(publisher=publisher))
    async with session_scope() as db:
        result = await registry.execute_structured(
            db,
            lesson_id,
            "write_on_board",
            json.dumps(
                {
                    "text": "Green plants manufacture food using sunlight.",
                    "style": "body",
                }
            ),
            response_id="resp-7",
        )
    assert result["ok"] is True
    sync = publisher.events[-1]["sync"]
    assert sync["response_id"] == "resp-7"
    assert sync["anchor_phrase"] == "Green plants manufacture food"
    assert sync["synchronization_mode"] == MODE_PHRASE_ANCHOR
