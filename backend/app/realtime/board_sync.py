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
  the anchor to a word index in the completed transcript.
* Alignment (in priority order): the hub receives transcript *deltas*
  interleaved with audio deltas in generation order, so a word's first
  appearance is causally tied to the cumulative audio samples received up
  to that moment. :class:`ResponseBoardSync` records that sample mark per
  delta word; a resolved anchor therefore maps to the *measured* sample
  segment in which its first word was generated (``causal_segment``),
  not to a word-count fraction of the whole response. Words past the
  delta-covered prefix are interpolated only inside the final segment
  between the last causal mark and the response total
  (``segment_interpolated``). Only when no causal evidence exists does
  the manifest fall back to sequential placement across the response
  (``sequential_fallback``, low confidence) -- never a whole-response
  ``anchor_word / total_words * total_samples`` guess presented as
  alignment.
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


#: Spoken number words -> digit tokens, so an anchor written with digits
#: ("3 miles", "2.5x") matches the same words spoken aloud ("three miles",
#: "two point five") and vice versa. "point"/"minus"/"negative" are dropped:
#: punctuation stripping already removes "." and "-", so "2.5" -> ["2","5"]
#: and "-4" -> ["4"] must align with their spoken forms token-for-token.
_NUMBER_WORDS: dict[str, str] = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100", "thousand": "1000",
    "million": "1000000",
}
_DROPPED_TOKENS = frozenset({"point", "minus", "negative"})


def normalize_to_words(text: str) -> list[str]:
    """Lowercase, strip punctuation, collapse whitespace -> word list.

    Mirrors ``app.realtime.transcript_triggers.normalize_to_words`` plus
    spoken-number normalization (see ``_NUMBER_WORDS``), duplicated here so
    this pure module has no app imports (the trigger system imports the
    board registry, which imports this module). The Flutter mirror is
    ``normalizeWords`` in board_reveal_coordinator.dart — keep in sync.
    """
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    words: list[str] = []
    for word in text.split():
        if word in _DROPPED_TOKENS:
            continue
        words.append(_NUMBER_WORDS.get(word, word))
    return words

#: Synchronization modes carried on the wire (board.event ``sync`` and the
#: ``board.sync`` manifest).
MODE_PHRASE_ANCHOR = "phrase_anchor"
MODE_SEQUENTIAL_FALLBACK = "sequential_fallback"
MODE_IMMEDIATE = "immediate"
#: Anchor mapped to the measured audio-sample segment in which its first
#: word's transcript delta was generated (hub arrival interleaving).
MODE_CAUSAL_SEGMENT = "causal_segment"
#: Anchor past the delta-covered prefix, interpolated only between the
#: last causal mark and the response total (final segment only).
MODE_SEGMENT_INTERPOLATED = "segment_interpolated"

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


def find_phrase_word_index_from(
    transcript_words: list[str], anchor_phrase: str | None, start: int
) -> int | None:
    """First whole-word occurrence of *anchor_phrase* at or after *start*.

    Board events register in teaching order, so a repeated anchor (e.g.
    "photosynthesis" named in an intro, then re-taught in its definition)
    must resolve to the occurrence that belongs to *this* event -- the
    next occurrence in spoken order -- not always the first mention.
    """
    if start <= 0:
        return find_phrase_word_index(transcript_words, anchor_phrase)
    if not anchor_phrase:
        return None
    phrase_words = normalize_to_words(anchor_phrase)
    if not phrase_words:
        return None
    if len(phrase_words) > 12:
        phrase_words = phrase_words[:12]
    n = len(phrase_words)
    if n > len(transcript_words):
        return None
    for i in range(start, len(transcript_words) - n + 1):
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
    """Sequential-fallback placement (legacy helper, kept for compatibility).

    The manifest no longer uses the proportional phrase branch: causal
    segment marks (see :meth:`ResponseBoardSync.sample_for_word`) are the
    alignment source. This helper now only places an event ordinal
    sequentially across the response audio. Returns ``(sample, mode)``;
    sample is ``None`` when the response carried no audio (reveal on
    response completion instead).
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
    #: Cumulative audio samples received after each audio delta (bounded).
    audio_chunk_end_samples: list[int] = field(default_factory=list)
    #: Per delta-word causal marks: audio-sample segment START for the
    #: words in each transcript delta (cumulative samples received when
    #: the *previous* delta arrived). Words in one delta were generated
    #: during the audio received since that previous delta, so their
    #: segment begins at that earlier cumulative count. Index i is the
    #: segment start for delta word i.
    word_sample_marks: list[int] = field(default_factory=list)
    _segment_start_samples: int = 0
    _event_ids: set[str] = field(default_factory=set, repr=False)
    flushed: bool = False

    # -- accumulation -------------------------------------------------------
    def add_transcript_delta(self, text: str) -> None:
        raw = text or ""
        if not raw.strip():
            return
        # Provider deltas usually carry their own leading space for a new
        # word; word-chunk callers do not. Join without inventing a space
        # when either side already has one at the boundary.
        existing = self.transcript_delta_text
        if existing and not existing.endswith((" ", "\t", "\n")) and not raw[:1].isspace():
            self.transcript_delta_text = f"{existing} {raw}"
        else:
            self.transcript_delta_text = f"{existing}{raw}"
        # Assign causal marks to any words not seen before this delta:
        # they were generated during the audio received since the previous
        # transcript delta, i.e. inside the segment
        # [_segment_start_samples, audio_samples]. Interpolate each word
        # inside its segment (word j of m is credited at the END of its
        # slot) instead of crediting every word at the segment start, so
        # later words in one delta are not revealed before they sound.
        words = normalize_to_words(self.transcript_delta_text)
        seg_start = self._segment_start_samples
        seg_end = self.audio_samples
        new_count = len(words) - len(self.word_sample_marks)
        if new_count > 0:
            span = max(0, seg_end - seg_start)
            for j in range(new_count):
                mark = seg_start + (span * (j + 1)) // new_count if span else seg_start
                self.word_sample_marks.append(mark)
        self._segment_start_samples = self.audio_samples

    def set_transcript_done(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self.transcript_done_text = text

    def add_audio_samples(self, count: int) -> None:
        if count > 0:
            self.audio_samples += int(count)
            self.audio_chunk_end_samples.append(self.audio_samples)
            if len(self.audio_chunk_end_samples) > 4096:
                del self.audio_chunk_end_samples[:1024]

    # -- causal alignment ---------------------------------------------------
    def causal_prefix(self) -> tuple[list[str], list[str], int]:
        """(done words, delta words, common-prefix length).

        Marks are only meaningful for the prefix where the final
        transcript and the streamed deltas agree word-for-word.
        """
        done_words = normalize_to_words(self.effective_transcript())
        delta_words = normalize_to_words(self.transcript_delta_text)
        prefix = 0
        for a, b in zip(done_words, delta_words):
            if a != b:
                break
            prefix += 1
        return done_words, delta_words, prefix

    def causal_marks_reliable(self, prefix_len: int) -> bool:
        """True when delta marks actually spread across the response audio.

        Guards against a provider that dumps the whole transcript before
        any audio (all marks identical): such marks carry no timing
        information and must not be trusted as alignment.
        """
        if prefix_len <= 0 or len(self.word_sample_marks) < prefix_len:
            return False
        marks = self.word_sample_marks[:prefix_len]
        if marks[-1] <= 0:
            return False
        distinct = len(set(marks))
        if distinct < 2:
            # A single-word response legitimately has one mark.
            return prefix_len == 1
        spread = marks[-1] - marks[0]
        total = self.audio_samples
        if total > 0 and spread < 0.05 * total and prefix_len >= 8:
            return False
        return True

    def sample_for_word(self, word_index: int, total_words: int) -> tuple[int | None, str, str, int | None]:
        """Resolve a spoken word index to (reveal_sample, mode, confidence, segment_end).

        Causal marks win; interpolation is confined to the final segment
        after the last marked word. Returns mode ``""`` when no causal
        evidence exists for this word.
        """
        if self.audio_samples <= 0 or total_words <= 0:
            return None, "", "low", None
        _done, _delta, prefix = self.causal_prefix()
        if prefix <= 0 or not self.causal_marks_reliable(prefix):
            return None, "", "low", None
        marks = self.word_sample_marks
        if word_index < prefix:
            start = marks[word_index]
            end = self.audio_samples
            for later in marks[word_index + 1 : prefix]:
                if later > start:
                    end = later
                    break
            return start, MODE_CAUSAL_SEGMENT, "high", end
        # Final-segment interpolation: between the last causal mark and
        # the response total, over the words the deltas never covered.
        last_mark = marks[prefix - 1]
        remaining_words = max(1, total_words - prefix + 1)
        offset = word_index - prefix + 1
        sample = last_mark + int(round((self.audio_samples - last_mark) * offset / remaining_words))
        return max(last_mark, min(sample, self.audio_samples)), MODE_SEGMENT_INTERPOLATED, "medium", self.audio_samples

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

    def manifest_entry(
        self,
        record: dict[str, Any],
        *,
        ordinal: int,
        count: int,
        search_from_word: int = 0,
    ) -> dict[str, Any]:
        transcript_words = normalize_to_words(self.effective_transcript())
        anchor = record.get("anchor_phrase")
        word_index = find_phrase_word_index_from(transcript_words, anchor, search_from_word)
        if word_index is None and search_from_word > 0:
            word_index = find_phrase_word_index(transcript_words, anchor)
        if word_index is None and anchor:
            # The model may have supplied a longer paraphrase; retry with
            # progressively shorter significant prefixes (3 words, then 2)
            # before using sequential fallback. A 2-word content match is
            # far better than an ordinal guess deep in the response.
            for max_words in (3, 2):
                short = _first_significant_phrase(str(anchor), max_words=max_words)
                if short and short != anchor:
                    word_index = find_phrase_word_index(transcript_words, short)
                    if word_index is not None:
                        break
        reveal_sample: int | None = None
        mode = MODE_SEQUENTIAL_FALLBACK
        confidence = "low"
        segment_start: int | None = None
        segment_end: int | None = None
        if word_index is not None and len(transcript_words) > 0:
            sample, causal_mode, causal_confidence, seg_end = self.sample_for_word(
                word_index, len(transcript_words)
            )
            if sample is not None:
                reveal_sample, mode, confidence = sample, causal_mode, causal_confidence
                segment_start, segment_end = sample, seg_end
        if reveal_sample is None:
            # No causal evidence: placement estimate across the response
            # audio (still playback-driven on the client), never presented
            # as phrase alignment. When the anchor word WAS found, place it
            # proportionally at that word (much closer to speech time than
            # an ordinal fraction); ordinal placement is the last resort.
            reveal_sample, mode = estimate_reveal_sample(
                word_index,
                len(transcript_words),
                self.audio_samples,
                fallback_ordinal=ordinal,
                fallback_count=count,
            )
            confidence = "low"
        entry: dict[str, Any] = {
            "event_id": record.get("event_id"),
            "sequence": record.get("sequence"),
            "anchor_phrase": anchor,
            "anchor_type": record.get("anchor_type") or "phrase",
            "anchor_word_index": word_index,
            "reveal_sample": reveal_sample,
            "segment_start_sample": segment_start,
            "segment_end_sample": segment_end,
            "synchronization_mode": mode,
            "confidence": confidence,
        }
        return entry

    def build_manifest(self, records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Build the ``board.sync`` payload for this response.

        ``records`` defaults to every registered event; late single-event
        manifests pass just the new record (ordinal/count still resolve
        against the full registration order when possible).

        Anchor occurrences are chosen in registration (teaching) order:
        an event whose anchor repeats an earlier event's anchor resolves
        to the *next* spoken occurrence, so a definition is not revealed
        at an earlier intro mention of the same term.
        """
        all_records = self.events
        chosen = records if records is not None else all_records
        transcript_words = normalize_to_words(self.effective_transcript())
        # Pre-resolve every registered event in order to know each chosen
        # record's spoken position.
        resolved_from: dict[str, int] = {}
        last_index = 0
        last_anchor_key: str | None = None
        for record in all_records:
            anchor = record.get("anchor_phrase")
            anchor_key = " ".join(normalize_to_words(str(anchor or ""))) or None
            start = last_index + 1 if (anchor_key is not None and anchor_key == last_anchor_key) else last_index
            idx = find_phrase_word_index_from(transcript_words, anchor, start)
            if idx is None and start > 0:
                idx = find_phrase_word_index(transcript_words, anchor)
            if idx is not None:
                resolved_from[str(record.get("event_id") or "")] = idx
                last_index = idx
                last_anchor_key = anchor_key
        entries: list[dict[str, Any]] = []
        for record in chosen:
            ordinal = next(
                (i for i, r in enumerate(all_records) if r.get("event_id") == record.get("event_id")),
                len(entries),
            )
            # Monotonic search start: previous registered event's anchor.
            search_from = 0
            if ordinal > 0:
                prev_id = str(all_records[ordinal - 1].get("event_id") or "")
                prev_idx = resolved_from.get(prev_id)
                prev_anchor = all_records[ordinal - 1].get("anchor_phrase")
                cur_key = " ".join(normalize_to_words(str(record.get("anchor_phrase") or "")))
                prev_key = " ".join(normalize_to_words(str(prev_anchor or "")))
                if prev_idx is not None:
                    search_from = prev_idx + 1 if (cur_key and cur_key == prev_key) else prev_idx
            entries.append(
                self.manifest_entry(
                    record, ordinal=ordinal, count=len(all_records), search_from_word=search_from
                )
            )
        return {
            "response_id": self.response_id,
            "total_words": len(transcript_words),
            "total_samples": self.audio_samples,
            "alignment_source": "causal_delta_interleave" if self.word_sample_marks else "none",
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

    def release_unflushed(self, response_id: str | None) -> list[str]:
        """Release a cancelled response's unflushed sync events as orphans.

        A speaking response that adopted a silent tool response's board
        events may be cancelled (barge-in) before its manifest is sent.
        Discarding its tracker then loses those events forever: the
        client still holds the board events under the producing response,
        which never speaks and never completes, wedging its reveal queue
        head-of-line (live 2026-12-12: board stayed blank despite writes
        settling ok). Re-orphaning lets the NEXT speaking response adopt
        the events and manifest them normally. Trackers whose manifest
        was already sent are simply discarded (the client owns them).
        """
        if not response_id:
            return []
        tracker = self._by_response.pop(response_id, None)
        if tracker is None or tracker.flushed or not tracker.events:
            return []
        orphan = self.get_or_create(f"orphan:{response_id}")
        if orphan is None:
            return []
        for record in tracker.events:
            orphan.register_event(record)
        return [response_id]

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
    "MODE_CAUSAL_SEGMENT",
    "MODE_IMMEDIATE",
    "MODE_PHRASE_ANCHOR",
    "MODE_SEGMENT_INTERPOLATED",
    "MODE_SEQUENTIAL_FALLBACK",
    "ResponseBoardSync",
    "ResponseBoardSyncRegistry",
    "current_response_id",
    "derive_anchor_phrase",
    "estimate_reveal_sample",
    "find_phrase_word_index",
    "find_phrase_word_index_from",
    "normalize_to_words",
    "pcm16_samples_from_b64",
]
