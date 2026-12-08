"""Speech-synchronized blackboard reveal metadata (phrase-level alignment).

Synchronization model (honest capabilities):

* Qwen Realtime exposes transcript *deltas* and a final transcript per
  response, plus sequenced PCM audio deltas -- but **no word-level
  timestamps** and no audio-to-text offsets in the events this integration
  consumes. Word-accurate sync is therefore not claimed.
* What *is* available deterministically per response: the full tutor
  transcript, the total spoken word count, the anchor phrase a board event
  belongs to (the words the tutor says as the content is taught), and the
  total number of PCM samples in the response audio.
* Each board event is consequently tagged with ``anchor_phrase`` and its
  response id when it is published. At audio-release time the hub resolves
  the anchor to a word index in the completed transcript and estimates the
  playback sample at which that phrase is reached, proportionally:
  ``reveal_sample ~= anchor_word_index / total_words * total_samples``.
  This assumes roughly uniform speaking rate within one response; it is a
  phrase-level estimate, not a provider timestamp.
* The Flutter reveal coordinator releases the event only when the *actual
  played* sample count (native playback progress) reaches that estimate.
  When no anchor resolves, events fall back to proportional sequential
  reveal across the response audio -- still driven by playback position,
  never by a timer or by network arrival time.

This module is pure (no I/O): the hub owns accumulation and transport.
"""
from __future__ import annotations

import contextvars
import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


def normalize_to_words(text: str) -> list[str]:
    """Lowercase, strip punctuation, collapse whitespace -> word list.

    Mirrors ``app.realtime.transcript_triggers.normalize_to_words`` exactly;
    duplicated here so this pure module has no app imports (the trigger
    system imports the board registry, which imports this module).
    """
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return [w for w in text.split() if w]

#: Synchronization modes carried on the wire (board.event ``sync`` and the
#: ``board.sync`` manifest).
MODE_PHRASE_ANCHOR = "phrase_anchor"
MODE_SEQUENTIAL_FALLBACK = "sequential_fallback"
MODE_IMMEDIATE = "immediate"

#: Hub sets this while executing a Qwen tool call so the registry/board
#: service can tag the events produced by that call with the owning response
#: id without changing the registry's public call signature (existing test
#: doubles replace ``execute_structured`` wholesale).
current_response_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "clasrum_board_sync_response_id", default=None
)

_MAX_ANCHOR_CHARS = 160
_MAX_TRACKED_RESPONSES = 16

# Leading list/heading markers that never survive into spoken text.
_MD_PREFIX_RE = re.compile(r"^[\s>\-*•·#]+")
# Words too generic to anchor a reveal on their own at the start of a line.
_ANCHOR_STOPWORDS = frozenset(
    {
        "the", "a", "an", "this", "that", "these", "those", "it", "its",
        "is", "are", "was", "were", "be", "been", "being", "to", "of", "in",
        "on", "for", "and", "or", "but", "so", "now", "here", "let", "us",
        "we", "you", "they", "he", "she", "i",
    }
)


def _clean_anchor_text(value: Any) -> str | None:
    """Normalize candidate anchor text: single line, no markdown markers."""
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    text = _MD_PREFIX_RE.sub("", text).strip().strip("*_`~")
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    return text[:_MAX_ANCHOR_CHARS]


def _first_significant_phrase(text: str, max_words: int = 4) -> str | None:
    """First up-to-``max_words`` words of *text*, skipping leading stopwords.

    The spoken anchor for a paragraph is usually its opening content words
    (e.g. "photosynthesis is the process ..." -> "photosynthesis is the
    process"). Leading stopwords are skipped only while at least one content
    word remains afterwards.
    """
    words = text.split()
    if not words:
        return None
    start = 0
    while start < len(words) - 1 and words[start].lower().strip(".,:;!?()[]{}\"'") in _ANCHOR_STOPWORDS:
        start += 1
    phrase = " ".join(words[start : start + max_words]).strip(" .,:;!?")
    return phrase or None


def derive_anchor_phrase(
    event_type: str | None,
    payload: dict[str, Any] | None,
    explicit: Any = None,
) -> str | None:
    """Derive the spoken anchor phrase for one board event.

    Priority: the model's explicit ``anchor_phrase`` (the exact words it is
    about to say), then the semantic subject of the event (definition term,
    heading, diagram/illustration title), then the opening significant words
    of the written text (first bullet for lists). Returns ``None`` when no
    usable anchor exists; the coordinator then uses sequential fallback.
    """
    cleaned_explicit = _clean_anchor_text(explicit)
    if cleaned_explicit:
        return cleaned_explicit
    data = payload if isinstance(payload, dict) else {}
    etype = str(event_type or "")
    if etype in {"write_definition", "definition"}:
        term = _clean_anchor_text(data.get("term"))
        if term:
            return term
    if etype in {"write_heading", "heading"} or data.get("heading_level"):
        heading = _clean_anchor_text(data.get("text") or data.get("title"))
        if heading:
            # Headings are short; cap at six words so the anchor stays a
            # phrase the tutor plausibly says verbatim.
            return " ".join(heading.split()[:6])
    title = _clean_anchor_text(data.get("title"))
    if title and etype in {"svg_illustration", "draw_plan", "draw_diagram"}:
        return " ".join(title.split()[:6])
    items = data.get("items")
    if isinstance(items, list) and items:
        first = _clean_anchor_text(items[0])
        if first:
            return _first_significant_phrase(first)
    for key in ("caption", "label", "text", "term", "latex"):
        candidate = _clean_anchor_text(data.get(key))
        if candidate:
            phrase = _first_significant_phrase(candidate)
            if phrase:
                return phrase
    return None


def find_phrase_word_index(transcript_words: list[str], anchor_phrase: str | None) -> int | None:
    """Word index of the first whole-word occurrence of *anchor_phrase*.

    Matching mirrors transcript triggers: case-insensitive, punctuation
    tolerant, whole words only. Returns ``None`` when absent/short.
    """
    if not anchor_phrase:
        return None
    phrase_words = normalize_to_words(anchor_phrase)
    if not phrase_words or len(phrase_words) > 12:
        # A very long anchor is a paraphrase, not a spoken phrase; the
        # caller falls back to a shorter derived prefix if configured.
        if len(phrase_words) > 12:
            phrase_words = phrase_words[:12]
        elif not phrase_words:
            return None
    n = len(phrase_words)
    if n > len(transcript_words):
        return None
    for i in range(len(transcript_words) - n + 1):
        if transcript_words[i : i + n] == phrase_words:
            return i
    return None


def estimate_reveal_sample(
    anchor_word_index: int | None,
    total_words: int,
    total_samples: int,
    *,
    fallback_ordinal: int | None = None,
    fallback_count: int | None = None,
) -> tuple[int | None, str]:
    """Estimate the playback sample at which an event should be revealed.

    Phrase mode: proportional to the anchor's word position in the response
    transcript over the response's total PCM samples. Sequential fallback:
    event ``ordinal`` of ``count`` is placed proportionally across the
    response audio. Returns ``(sample, mode)``; sample is ``None`` when the
    response carried no audio (reveal on response completion instead).
    """
    if total_samples <= 0:
        return None, MODE_SEQUENTIAL_FALLBACK
    if anchor_word_index is not None and total_words > 0:
        sample = int(round((anchor_word_index / total_words) * total_samples))
        return max(0, min(sample, total_samples)), MODE_PHRASE_ANCHOR
    if fallback_ordinal is not None and fallback_count:
        fraction = (fallback_ordinal + 1) / (fallback_count + 1)
        return max(0, min(int(round(fraction * total_samples)), total_samples)), MODE_SEQUENTIAL_FALLBACK
    return 0, MODE_SEQUENTIAL_FALLBACK


def pcm16_samples_from_b64(value: Any) -> int:
    """Number of PCM16 mono samples in a base64 audio delta (no decode)."""
    if not isinstance(value, str) or not value:
        return 0
    padding = len(value) - len(value.rstrip("="))
    n_bytes = (len(value) * 3) // 4 - padding
    return max(0, n_bytes // 2)


@dataclass
class ResponseBoardSync:
    """Per-response accumulation used to build the ``board.sync`` manifest.

    The hub registers every board event published for the response (in board
    sequence order), accumulates tutor transcript fragments plus the final
    transcript, and counts response audio samples as deltas are buffered.
    At audio-release time :meth:`build_manifest` resolves anchors against
    the completed transcript.
    """

    response_id: str
    transcript_delta_text: str = ""
    transcript_done_text: str | None = None
    audio_samples: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    _event_ids: set[str] = field(default_factory=set, repr=False)
    flushed: bool = False

    # -- accumulation -------------------------------------------------------
    def add_transcript_delta(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self.transcript_delta_text = f"{self.transcript_delta_text} {text}".strip()

    def set_transcript_done(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self.transcript_done_text = text

    def add_audio_samples(self, count: int) -> None:
        if count > 0:
            self.audio_samples += int(count)

    def register_event(self, record: dict[str, Any]) -> bool:
        """Register one published board event. Duplicates are ignored."""
        event_id = str(record.get("event_id") or "")
        if not event_id or event_id in self._event_ids:
            return False
        self._event_ids.add(event_id)
        self.events.append(record)
        return True

    # -- resolution -----------------------------------------------------------
    def effective_transcript(self) -> str:
        """Final transcript when known, else accumulated delta fragments."""
        if self.transcript_done_text:
            return self.transcript_done_text
        return self.transcript_delta_text

    def manifest_entry(self, record: dict[str, Any], *, ordinal: int, count: int) -> dict[str, Any]:
        transcript_words = normalize_to_words(self.effective_transcript())
        anchor = record.get("anchor_phrase")
        word_index = find_phrase_word_index(transcript_words, anchor)
        if word_index is None and anchor:
            # The model may have supplied a longer paraphrase; retry with a
            # shorter significant prefix before using sequential fallback.
            short = _first_significant_phrase(str(anchor), max_words=3)
            if short and short != anchor:
                word_index = find_phrase_word_index(transcript_words, short)
        reveal_sample, mode = estimate_reveal_sample(
            word_index,
            len(transcript_words),
            self.audio_samples,
            fallback_ordinal=ordinal,
            fallback_count=count,
        )
        entry: dict[str, Any] = {
            "event_id": record.get("event_id"),
            "sequence": record.get("sequence"),
            "anchor_phrase": anchor,
            "anchor_word_index": word_index,
            "reveal_sample": reveal_sample,
            "synchronization_mode": mode,
        }
        return entry

    def build_manifest(self, records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Build the ``board.sync`` payload for this response.

        ``records`` defaults to every registered event; late single-event
        manifests pass just the new record (ordinal/count still resolve
        against the full registration order when possible).
        """
        all_records = self.events
        chosen = records if records is not None else all_records
        entries: list[dict[str, Any]] = []
        for record in chosen:
            ordinal = next(
                (i for i, r in enumerate(all_records) if r.get("event_id") == record.get("event_id")),
                len(entries),
            )
            entries.append(self.manifest_entry(record, ordinal=ordinal, count=len(all_records)))
        return {
            "response_id": self.response_id,
            "total_words": len(normalize_to_words(self.effective_transcript())),
            "total_samples": self.audio_samples,
            "events": entries,
        }


class ResponseBoardSyncRegistry:
    """Bounded per-socket store of per-response sync trackers."""

    def __init__(self, max_responses: int = _MAX_TRACKED_RESPONSES) -> None:
        self._max = max(1, int(max_responses))
        self._by_response: dict[str, ResponseBoardSync] = {}

    def get_or_create(self, response_id: str) -> ResponseBoardSync | None:
        response_id = (response_id or "").strip()
        if not response_id:
            return None
        tracker = self._by_response.get(response_id)
        if tracker is not None:
            return tracker
        if len(self._by_response) >= self._max:
            # Evict the oldest non-flushed tracker first, then the oldest.
            for stale_id, stale in list(self._by_response.items()):
                if not stale.flushed:
                    self._by_response.pop(stale_id, None)
                    break
            else:
                self._by_response.pop(next(iter(self._by_response)), None)
        tracker = ResponseBoardSync(response_id=response_id)
        self._by_response[response_id] = tracker
        return tracker

    def get(self, response_id: str | None) -> ResponseBoardSync | None:
        if not response_id:
            return None
        return self._by_response.get(response_id)

    def discard(self, response_id: str | None) -> None:
        if response_id:
            self._by_response.pop(response_id, None)

    def adopt_orphans_into(self, target_response_id: str) -> list[str]:
        """Move sync records from silent (tool-only) responses to the speaker.

        In this hub's flow a board tool call completes inside a response that
        carries no audio at all; the spoken explanation is the hub-requested
        *continuation* response that follows it. A tracker with registered
        events but zero audio samples and no manifest sent yet is therefore
        an orphan: its events belong to the next speaking response. Adopting
        them lets the manifest resolve anchors against the transcript and
        audio totals of the response the student actually hears.
        """
        target_id = (target_response_id or "").strip()
        if not target_id:
            return []
        target = self.get_or_create(target_id)
        assert target is not None
        adopted: list[str] = []
        for source_id, source in list(self._by_response.items()):
            if source_id == target_id:
                continue
            if not source.events or source.flushed or source.audio_samples > 0:
                continue
            for record in source.events:
                target.register_event(record)
            if source.transcript_delta_text and not target.transcript_delta_text:
                target.transcript_delta_text = source.transcript_delta_text
            if target.transcript_done_text is None and source.transcript_done_text:
                target.transcript_done_text = source.transcript_done_text
            self._by_response.pop(source_id, None)
            adopted.append(source_id)
        return adopted

    def __len__(self) -> int:
        return len(self._by_response)


__all__ = [
    "MODE_IMMEDIATE",
    "MODE_PHRASE_ANCHOR",
    "MODE_SEQUENTIAL_FALLBACK",
    "ResponseBoardSync",
    "ResponseBoardSyncRegistry",
    "current_response_id",
    "derive_anchor_phrase",
    "estimate_reveal_sample",
    "find_phrase_word_index",
    "pcm16_samples_from_b64",
]
