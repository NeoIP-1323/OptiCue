"""Decide whether a gap between two timed source units falls inside one spoken word.

The aligner times Japanese speech in small units, often single characters. A gap
between two of those units can be inside one word, so a pause split there would
leave that word divided across two cues.

A boundary is treated as inside one spoken word when:
- a dictionary word starts before the boundary and ends after it, and the
  tokenizer also keeps both sides inside one token. A dictionary entry that is
  only the start of the next word, such as the first characters of the following
  word, does not join the two sides;
- both sides are katakana and the boundary looks like a split inside one
  katakana word: one side is a single katakana character, or the other side
  begins or ends with a long-vowel mark or a small katakana. Two longer
  katakana words are not joined only because both are katakana;
- the left unit ends with a small kana and the right unit starts with hiragana;
- the right side starts with an honorific suffix attached to the word before it,
  and that suffix is not the start of a longer word.

A unit that carries sentence punctuation is the end of its phrase, so that
boundary is not treated as inside a word.
"""
from __future__ import annotations

import os
import pickle
import re
from typing import Any

from .japanese import HONORIFICS, PARTICLES

_PUNCT = set("。、，,.!?！？…")
_SMALL = set("ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮ")
_LONG = set("ーｰ")
_DICT: dict | None = None
_KKS = None


def _dictionary() -> dict:
    global _DICT
    if _DICT is None:
        try:
            import pykakasi
            path = os.path.join(os.path.dirname(pykakasi.__file__), "data", "kanwadict4.db")
            with open(path, "rb") as fh:
                loaded = pickle.load(fh)
            _DICT = loaded if isinstance(loaded, dict) else {}
        except Exception:
            _DICT = {}
    return _DICT


def _is_entry(text: str) -> bool:
    if len(text) < 2:
        return False
    table = _dictionary().get(ord(text[0]))
    return isinstance(table, dict) and text in table


def _katakana(ch: str) -> bool:
    return "\u30a0" <= ch <= "\u30ff"


def _hiragana(ch: str) -> bool:
    return "\u3040" <= ch <= "\u309f"


def _has_punct(text: str) -> bool:
    return any(ch in _PUNCT for ch in text or "")


def _unit(word: dict[str, Any] | str) -> str:
    if isinstance(word, dict):
        return str(word.get("text") or "")
    return str(word or "")


def _tokens(text: str) -> list[str]:
    global _KKS
    try:
        if _KKS is None:
            import pykakasi
            _KKS = pykakasi.kakasi()
        return [str(t.get("orig") or "") for t in _KKS.convert(text)]
    except Exception:
        return []


def _token_crosses(units: list[Any], index: int) -> bool:
    """True when one tokenizer token contains characters from both sides."""
    left = "".join(_unit(u) for u in units[max(0, index - 8): index + 1])
    right = "".join(_unit(u) for u in units[index + 1: index + 9])
    cut = len(left)
    if cut <= 0 or not right:
        return False
    pos = 0
    crossed = False
    saw = False
    for tok in _tokens(left + right):
        if not tok:
            continue
        saw = True
        start = pos
        pos += len(tok)
        if start < cut < pos:
            crossed = True
            break
    if not saw:
        return True
    return crossed


def _katakana_run_left(text: str) -> str:
    i = len(text)
    while i > 0 and (_katakana(text[i - 1]) or text[i - 1] in _LONG):
        i -= 1
    return text[i:]


def _katakana_run_right(text: str) -> str:
    i = 0
    while i < len(text) and (_katakana(text[i]) or text[i] in _LONG):
        i += 1
    return text[:i]


def _katakana_split_inside_word(left_unit: str, right_unit: str) -> bool:
    left_run = _katakana_run_left(left_unit)
    right_run = _katakana_run_right(right_unit)
    if not left_run or not right_run:
        return False
    if len(left_run) <= 1 or len(right_run) <= 1:
        return True
    if left_run[-1] in _LONG or left_run[-1] in _SMALL:
        return True
    if right_run[0] in _LONG or right_run[0] in _SMALL:
        return True
    return False


def _only_particles(text: str) -> bool:
    return bool(text) and all(ch in PARTICLES or ch in _PUNCT for ch in text)


def _honorific_is_suffix(right_clean: str) -> bool:
    """True when the right side begins with an honorific used as a suffix."""
    for honorific in sorted(HONORIFICS, key=len, reverse=True):
        if not right_clean.startswith(honorific):
            continue
        rest = right_clean[len(honorific):]
        if not rest or rest[0] in _PUNCT or _only_particles(rest):
            return True
        tokens = _tokens(right_clean)
        first = tokens[0] if tokens else ""
        if first == honorific:
            return True
        if first.startswith(honorific):
            tail = first[len(honorific):]
            if not tail or _only_particles(tail) or tail[0] in _PUNCT:
                return True
            return False
        # The honorific is not its own token. Join only when the following
        # characters do not continue it into a longer word.
        if rest[0] in PARTICLES:
            return True
        return False
    return False


def boundary_inside_spoken_word(
    units: list[Any],
    index: int,
) -> bool:
    """True when the boundary after units[index] is inside one spoken word."""
    if index < 0 or index + 1 >= len(units):
        return False
    left_unit = _unit(units[index])
    right_unit = _unit(units[index + 1])
    if not left_unit or not right_unit:
        return False
    if _has_punct(left_unit[-1]) or _has_punct(right_unit[0]):
        return False
    left = "".join(_unit(u) for u in units[max(0, index - 5): index + 1])
    right = "".join(_unit(u) for u in units[index + 1: index + 7])
    # Bound dictionary work even for a malformed multi-sentence speech token.
    left, right = left[-24:], right[:24]
    dictionary_cross = False
    for a in range(len(left)):
        for b in range(1, len(right) + 1):
            piece = left[a:] + right[:b]
            if _is_entry(piece):
                dictionary_cross = True
                break
        if dictionary_cross:
            break
    if dictionary_cross and _token_crosses(units, index):
        return True
    if _katakana(left_unit[-1]) and _katakana(right_unit[0]) and _katakana_split_inside_word(left_unit, right_unit):
        return True
    if left_unit[-1] in _SMALL and _hiragana(right_unit[0]):
        return True
    right_clean = re.sub(r"\s+", "", right)
    left_end = left_unit[-1]
    name_like_left = _katakana(left_end) or ("\u3400" <= left_end <= "\u9fff")
    if name_like_left and _honorific_is_suffix(right_clean):
        return True
    return False
