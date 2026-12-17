"""Deterministic phrase-to-character alignment for speech-synchronized reveals.

Grok TTS returns per-character timings for the *input text*, so aligning a
model-authored anchor phrase means finding that phrase's character span in the
spoken text.  The matcher is token-based and tolerant of punctuation,
apostrophes/contractions, unicode dashes and spoken math symbols ("=" →
"equals"), while repeated anchors resolve monotonically (second mention, not
the first).

No timestamps are invented here: on failure the caller keeps the existing
deterministic reveal fallback.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:['\u2019][A-Za-z0-9]+)*|[=+\-\u2212\u00d7\u00f7\u00b2\u00b3\u00b0%\u2248\u2260\u2264\u2265\u2192\u221e\u03c0\u03b8\u03b1\u03b2\u0394\u221a]")

#: Spoken forms of symbols a tutor may put in an anchor phrase.
MATH_WORDS: dict[str, str] = {
    "=": "equals",
    "+": "plus",
    "-": "minus",
    "\u2212": "minus",
    "\u00d7": "times",
    "\u00f7": "divided",
    "\u00b2": "squared",
    "\u00b3": "cubed",
    "\u00b0": "degrees",
    "%": "percent",
    "\u2248": "approximately",
    "\u2260": "not",
    "\u2264": "less",
    "\u2265": "greater",
    "\u2192": "to",
    "\u221e": "infinity",
    "\u03c0": "pi",
    "\u03b8": "theta",
    "\u03b1": "alpha",
    "\u03b2": "beta",
    "\u0394": "delta",
    "\u221a": "root",
}

#: Contractions are expanded so "don't" matches "do not" and vice versa.
_CONTRACTIONS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"n['\u2019]t$"), ("not",)),
    (re.compile(r"['\u2019]re$"), ("are",)),
    (re.compile(r"['\u2019]ll$"), ("will",)),
    (re.compile(r"['\u2019]ve$"), ("have",)),
    (re.compile(r"['\u2019]m$"), ("am",)),
    (re.compile(r"['\u2019]d$"), ("would",)),
    (re.compile(r"['\u2019]s$"), ("is",)),
)

_STOPWORDS = frozenset(
    {
        "the", "a", "an", "this", "that", "these", "those", "it", "its", "is",
        "are", "was", "were", "be", "been", "being", "to", "of", "in", "on",
        "for", "and", "or", "but", "so", "now", "here", "let", "us", "we",
        "you", "they", "he", "she", "i", "as", "at", "by", "with",
    }
)


@dataclass(frozen=True)
class TextToken:
    raw: str
    normalized: tuple[str, ...]
    start: int
    end: int


@dataclass(frozen=True)
class AlignmentResult:
    char_start: int
    char_end: int
    word_index: int
    confidence: str  # high | medium
    matched_tokens: int


def _expand(raw: str) -> tuple[str, ...]:
    lowered = unicodedata.normalize("NFKC", raw).lower().replace("\u2019", "'")
    if lowered in MATH_WORDS:
        return (MATH_WORDS[lowered],)
    for pattern, replacement in _CONTRACTIONS:
        if pattern.search(lowered):
            stem = pattern.sub("", lowered)
            return (stem,) + replacement if stem else replacement
    return (lowered,)


def tokenize(text: str) -> list[TextToken]:
    """Tokens with original character spans; contractions expand in place."""
    tokens: list[TextToken] = []
    for match in _TOKEN_RE.finditer(text or ""):
        raw = match.group(0)
        tokens.append(
            TextToken(
                raw=raw,
                normalized=_expand(raw),
                start=match.start(),
                end=match.end(),
            )
        )
    return tokens


def _flatten(tokens: list[TextToken]) -> list[tuple[str, int, int]]:
    flat: list[tuple[str, int, int]] = []
    for token in tokens:
        for word in token.normalized:
            flat.append((word, token.start, token.end))
    return flat


def _find(
    haystack: list[tuple[str, int, int]], needle: list[str], start_index: int
) -> int | None:
    if not needle:
        return None
    limit = len(haystack) - len(needle)
    for index in range(max(0, start_index), limit + 1):
        if all(haystack[index + offset][0] == word for offset, word in enumerate(needle)):
            return index
    return None


def word_index_at(tokens: list[TextToken], char_index: int) -> int:
    count = 0
    for token in tokens:
        if token.start >= char_index:
            return count
        count += 1
    return count


def find_phrase_span(
    phrase: str, text: str, *, search_from_char: int = 0
) -> AlignmentResult | None:
    """Locate *phrase* in *text*, returning its character span and confidence.

    Exact normalized token match first; then progressively shorter prefixes of
    the phrase's content words (3, then 2) as a medium-confidence fallback.
    """
    phrase_tokens = tokenize(phrase)
    text_tokens = tokenize(text)
    if not phrase_tokens or not text_tokens:
        return None
    haystack = _flatten(text_tokens)
    needle = [word for token in phrase_tokens for word in token.normalized]
    start_index = 0
    if search_from_char > 0:
        start_index = next(
            (i for i, (_, start, _) in enumerate(haystack) if start >= search_from_char),
            len(haystack),
        )
    index = _find(haystack, needle, start_index)
    confidence = "high"
    matched = len(needle)
    if index is None:
        content = [
            word for word in needle if word not in _STOPWORDS
        ]
        for size in (3, 2):
            if len(content) < size:
                continue
            prefix = content[:size]
            index = _find(haystack, prefix, start_index)
            if index is not None:
                needle = prefix
                matched = size
                confidence = "medium"
                break
    if index is None:
        return None
    char_start = haystack[index][1]
    char_end = haystack[index + matched - 1][2]
    return AlignmentResult(
        char_start=char_start,
        char_end=char_end,
        word_index=index,
        confidence=confidence,
        matched_tokens=matched,
    )


def phrase_at_fraction(
    text: str, fraction: float, *, max_words: int = 5
) -> str | None:
    """A short phrase from *text* at a relative position (0..1).

    Used when a board operation has no model-authored anchor: the phrase is
    taken verbatim from the spoken text, so it is always findable by
    :func:`find_phrase_span` and can be timed against the utterance.
    """
    tokens = tokenize(text)
    if not tokens:
        return None
    position = min(max(int(len(tokens) * float(fraction)), 0), len(tokens) - 1)
    phrase = " ".join(token.raw for token in tokens[position : position + max_words])
    return phrase.strip() or None


def anchor_phrases_for_operation(
    segment: "object",
    operation_id: str,
) -> list[str]:
    """Anchor phrases bound to one operation, in segment order."""
    anchors = getattr(segment, "anchors", []) or []
    phrases: list[str] = []
    for anchor in anchors:
        try:
            if operation_id in anchor.operation_ids:
                phrases.append(anchor.phrase)
        except AttributeError:  # pragma: no cover - defensive
            continue
    return phrases


__all__ = [
    "AlignmentResult",
    "MATH_WORDS",
    "TextToken",
    "anchor_phrases_for_operation",
    "find_phrase_span",
    "phrase_at_fraction",
    "tokenize",
    "word_index_at",
]
