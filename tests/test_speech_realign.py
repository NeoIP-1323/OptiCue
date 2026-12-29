"""Source-preserving partial re-alignment of overlong speech tokens."""

from __future__ import annotations

import pytest

from app.speech_chunks import realign_extended_word


def word(text, a, b, timing="measured"):
    return {"text": text, "start": a, "end": b, "timing": timing, "chunk": 4}


def verify(original, result):
    assert result and "".join(w["text"] for w in result) == original["text"]
    assert all(w["chunk"] == original["chunk"] for w in result)
    previous = original["start"]
    for w in result:
        assert previous <= w["start"] < w["end"] <= original["end"]
        previous = w["end"]


def test_good_prefix_survives_decoder_loop_without_inventing_suffix_times():
    original = word("新しい計画を立てた。そこから長い旅が始まります。", 10, 24)
    parts = [
        word("新しい", 10.1, 11),
        word("計画", 11, 12),
        word("を", 12, 12.4),
        word("立てた", 12.5, 13.2),
        word("そこから", 14, 15.5),
    ]
    parts.extend(word("yo", 16 + i / 10, 16 + (i + 1) / 10) for i in range(65))
    result = realign_extended_word(original, parts)
    verify(original, result)
    assert all(w["timing"] == "measured" for w in result[:-1])
    assert result[-1] == word("長い旅が始まります。", 15.5, 24, "estimated")


def test_an_unmatched_number_never_gets_the_recognized_numbers_exact_time():
    original = word("We bought 14 notebooks for April.", 1, 9)
    parts = [
        word("we", 1, 1.6),
        word("bought", 1.8, 2.2),
        word("17", 3, 4),
        word("notebooks", 5, 6),
        word("for", 6, 6.5),
        word("April", 7.5, 9),
    ]
    result = realign_extended_word(original, parts)
    verify(original, result)
    assert result[2] == word("14 ", 2.2, 5, "estimated")
    assert result[3] == word("notebooks ", 5, 6)


def test_mixed_tokens_require_a_complete_match_and_room_for_missing_speech():
    original = word("Listen closely to the singer again.", 0, 12)
    parts = [
        word("Listen", 0, 1.2),
        word("closely", 1.2, 2),
        word("to the", 2, 3),
        word("speaker", 3, 4, "restored"),
        word("again", 4.3, 12),
    ]
    result = realign_extended_word(original, parts)
    verify(original, result)
    assert result[-2] == word("singer ", 3, 4.3, "estimated")
    # Omitting a word and leaving no gap must not produce a zero-duration token.
    parts = parts[:3] + [word("again", 3, 12)]
    result = realign_extended_word(original, parts)
    verify(original, result)
    assert result[-1] == word("singer again.", 3, 12, "estimated")


def test_original_case_and_decomposed_accents_survive_matching():
    original = word("  Cafe\u0301,  au lait s'il vous plaît!", 0, 6)
    parts = [
        word("café", 0, 1),
        word("au", 1, 2),
        word("lait", 2, 3),
        word("s'il", 3, 4),
        word("vous", 4, 5),
        word("plaît", 5, 6),
    ]
    result = realign_extended_word(original, parts)
    verify(original, result)
    assert all(w["timing"] == "measured" for w in result)


@pytest.mark.parametrize(
    "parts",
    [
        [word("again", 0, 1), word("here", 1, 2)],  # ambiguous occurrence
        [word("again", 0, 4, "estimated"), word("here", 4, 8, "estimated")],
        [word("again", 0, 1), word("here", float("nan"), 8)],
        [word("different", 0, 3), word("words", 3, 7)],
        [word("yo" * 50000, 0, 8)],
    ],
)
def test_declines_weak_or_ambiguous_evidence(parts):
    assert realign_extended_word(word("Again here, again here.", 0, 8), parts) is None
