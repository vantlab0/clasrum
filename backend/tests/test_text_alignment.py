"""Anchor phrase -> character span alignment for timestamp reveals."""
from __future__ import annotations

from app.teaching.text_alignment import find_phrase_span, tokenize, word_index_at


def test_punctuation_and_case_are_tolerated():
    text = "Force, equals mass times acceleration!"
    result = find_phrase_span("force equals mass", text)
    assert result is not None
    assert result.confidence == "high"
    assert text[result.char_start : result.char_end] == "Force, equals mass"


def test_contractions_match_expanded_forms():
    text = "You don't lose mass when the force changes."
    result = find_phrase_span("do not lose mass", text)
    assert result is not None
    assert text[result.char_start : result.char_end] == "don't lose mass"


def test_math_symbols_match_spoken_equivalents():
    text = "The result is F = ma for a net force."
    result = find_phrase_span("F equals ma", text)
    assert result is not None
    assert text[result.char_start : result.char_end] == "F = ma"


def test_repeated_words_resolve_monotonically():
    text = "mass matters and mass changes"
    first = find_phrase_span("mass", text)
    second = find_phrase_span("mass", text, search_from_char=first.char_end)
    assert first is not None and second is not None
    assert first.char_start == 0
    assert second.char_start == text.rindex("mass")


def test_stopword_prefix_falls_back_to_content_words():
    text = "quick brown fox jumps"
    result = find_phrase_span("the quick brown fox", text)
    assert result is not None
    assert result.confidence == "medium"
    assert result.matched_tokens == 3


def test_no_match_returns_none():
    assert find_phrase_span("photosynthesis", "Force equals mass") is None
    assert find_phrase_span("", "Force equals mass") is None


def test_unicode_and_apostrophes():
    text = "Newton\u2019s second law: F\u00d7m."
    result = find_phrase_span("newton's second law", text)
    assert result is not None
    assert result.char_start == 0


def test_phrase_at_fraction_is_always_findable():
    from app.teaching.text_alignment import phrase_at_fraction

    text = "Newton's second law says force equals mass times acceleration."
    for fraction in (0.0, 0.25, 0.5, 0.9, 1.0):
        phrase = phrase_at_fraction(text, fraction)
        assert phrase
        assert find_phrase_span(phrase, text) is not None


def test_word_index_at():
    text = "alpha beta gamma"
    tokens = tokenize(text)
    assert word_index_at(tokens, 0) == 0
    assert word_index_at(tokens, text.index("beta")) == 1
    assert word_index_at(tokens, 10_000) == 3
