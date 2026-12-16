"""Provider character timings: defensive merge and lookup."""
from __future__ import annotations

import pytest

from app.teaching.speech import (
    MockSpeechProvider,
    SpeechChunk,
    SpeechCoordinator,
    SpeechTimeline,
    parse_graph_times,
)


def test_full_timeline_merge_and_lookup():
    text = "Force equals mass."
    timeline = SpeechTimeline(text)
    chars = list(text)
    times = [(index * 0.1, index * 0.1 + 0.08) for index in range(len(chars))]
    assert timeline.merge(chars, times, duration=len(chars) * 0.1)
    assert timeline.complete
    assert timeline.time_for_char(0) == (0.0, 0.08)
    start, end = timeline.time_for_span(6, 12)  # "equals"
    assert start == pytest.approx(0.6)
    assert end == pytest.approx(1.18)


def test_continuation_frames_append_in_order():
    text = "abcdefghij"
    timeline = SpeechTimeline(text)
    assert timeline.merge(list("abcd"), [(0, 1), (1, 2), (2, 3), (3, 4)])
    assert timeline.merge(list("efgh"), [(4, 5), (5, 6), (6, 7), (7, 8)])
    assert timeline.merge(list("ij"), [(8, 9), (9, 10)])
    assert "".join(timeline.chars) == text
    assert timeline.complete
    assert timeline.time_for_char(5) == (5, 6)
    assert timeline.malformed == 0


def test_prefix_repeat_updates_without_duplicating():
    timeline = SpeechTimeline("abcd")
    timeline.merge(list("abc"), [(0, 1), (1, 2), (2, 3)])
    timeline.merge(list("ab"), [(0.0, 0.5), (0.5, 1.5)])
    assert "".join(timeline.chars) == "abc"
    assert timeline.times[0] == (0.0, 0.5)
    assert timeline.updates == 2


def test_continuation_substring_update_fills_later_segment():
    timeline = SpeechTimeline("abcdef")
    timeline.merge(list("abc"), [(0, 1), (1, 2), (2, 3)])
    assert timeline.merge(list("def"), [(3, 4), (4, 5), (5, 6)]) is True
    assert "".join(timeline.chars) == "abcdef"
    assert timeline.time_for_char(4) == (4, 5)


def test_non_matching_update_is_discarded():
    timeline = SpeechTimeline("abcdef")
    timeline.merge(list("abc"), [(0, 1), (1, 2), (2, 3)])
    assert timeline.merge(list("xyz"), [(3, 4), (4, 5), (5, 6)]) is False
    # Unrelated timing data is never guessed into the timeline.
    assert timeline.malformed == 1
    assert len(timeline.chars) == 3


@pytest.mark.parametrize(
    "chars,times",
    [
        (["a", "b"], [(0, 1)]),  # length mismatch
        (["a"], [(-1, 1)]),  # negative start
        (["a", "b"], [(0, 2), (1, 3)]),  # non-monotonic
        ([], []),  # empty
    ],
)
def test_malformed_timestamps_are_rejected(chars, times):
    timeline = SpeechTimeline("ab")
    assert timeline.merge(chars, times) is False
    assert timeline.malformed == 1
    assert timeline.chars == []


def test_parse_graph_times_accepts_lists_and_objects():
    assert parse_graph_times([[0.1, 0.2], [0.2, 0.4]]) == [(0.1, 0.2), (0.2, 0.4)]
    assert parse_graph_times([{"start": 0.1, "end": 0.2}]) == [(0.1, 0.2)]
    assert parse_graph_times([{"bad": 1}]) == []
    assert parse_graph_times("nope") == []


class _TimedProvider:
    name = "timed"

    def __init__(self, text: str) -> None:
        self.text = text

    async def synthesize(self, request):
        chars = tuple(self.text)
        times = tuple((index * 0.2, index * 0.2 + 0.1) for index in range(len(chars)))
        yield SpeechChunk(
            utterance_id=request.utterance_id,
            segment_id=request.segment_id,
            sequence=0,
            audio=b"\x00\x00",
            sample_rate=24000,
            graph_chars=chars,
            graph_times=times,
            audio_duration=len(chars) * 0.2,
        )


@pytest.mark.asyncio
async def test_coordinator_keeps_timeline_per_utterance():
    text = "abc"
    request = __import__("app.teaching.speech", fromlist=["SpeechSynthesisRequest"]).SpeechSynthesisRequest(
        text=text, lesson_id="lesson_1", segment_id="seg_1", utterance_id="utt_1"
    )
    coordinator = SpeechCoordinator(_TimedProvider(text))
    async for _ in coordinator.stream(request):
        pass
    timeline = coordinator.timeline("utt_1")
    assert timeline is not None
    assert "".join(timeline.chars) == "abc"
    assert timeline.time_for_char(2) == (0.4, 0.5)
    assert coordinator.timeline("missing") is None
