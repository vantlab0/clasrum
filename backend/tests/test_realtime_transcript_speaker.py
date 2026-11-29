"""Student ASR events must not be labelled as tutor speech."""
from __future__ import annotations

from app.realtime.hub import LessonRealtimeHub


def test_input_transcription_is_student() -> None:
    hub = LessonRealtimeHub()
    entry = hub._transcript_entry_from_qwen(
        "lesson-1",
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "transcript": "I think the answer is osmosis",
        },
    )
    assert entry is not None
    assert entry["speaker"] == "student"


def test_output_transcription_is_tutor() -> None:
    hub = LessonRealtimeHub()
    entry = hub._transcript_entry_from_qwen(
        "lesson-1",
        {
            "type": "response.audio_transcript.done",
            "transcript": "Let us look at the first principle",
        },
    )
    assert entry is not None
    assert entry["speaker"] == "tutor"
