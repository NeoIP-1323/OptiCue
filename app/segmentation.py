"""Select a path through timed speech units before translating a passage.

Every cut is a token edge. No model output, balancing code or line wrapper is
allowed to manufacture a new timestamp. Costs are relative, not seconds.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
import unicodedata

from .word_boundary import boundary_inside_spoken_word
from .spaced_numbers import join_spaced_digits

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af]")
_END = re.compile(r"""[.!?。！？…]['"”’)]?$""")
_CLAUSE = re.compile(r"[,:;、，；：]$")
_STICK = re.compile(r"^(?:[,.!?;:%。，！？；：、）)\]’]|['’]\w)")
# Keep amounts/units, initials, code, links, addresses and proper-name sequences together.
_PROTECT = re.compile(
    r"(?:https?://|www\.)\S+|(?<![\w.+-])[\w.+-]{1,128}@[\w.-]{1,253}\.\w+|"
    r"(?<!\d)\d[\d.,:/-]{0,32}\s*(?:%|°[CF]?|[a-zA-Zµμ]{1,4}\b)|"
    r"(?<!\w)(?:[A-Z]\.\s*)+[A-Z]\.?|"
    r"(?<!\w)[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b|"
    r"(?<!\w)\w+(?:[./@:-]\w+)+"
)


# Weak grammar preferences only. A pause or a long phrase can override them.
_UNFINISHED = re.compile(
    r"(?:a|an|the|for|to|of|from|with|by|in|at|into|on|and|or|as|my|your|our|their|its|his|her)", re.I
)
_JP_SUFFIX = re.compile(
    r"^(?:[ぁぃぅぇぉゃゅょっァィゥェォャュョー]|ん[だで]|です|ます|ない|ました|[をがはにでとのもよね]$)"
)


@dataclass(frozen=True)
class Policy:
    width: int = 42
    seconds: float = 7.0
    pause: float = 0.7
    minimum: float = 0.5
    cps: float = 25.0

    def __post_init__(self):
        if not all(
            math.isfinite(v) and v > 0 for v in (self.width, self.seconds, self.pause, self.minimum, self.cps)
        ):
            raise ValueError("Subtitle timing and width limits must be positive")


def width(text: str) -> int:
    return sum(
        0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
        for ch in text.replace("\n", " ")
    )


def join_units(tokens):
    out = []
    for t in tokens:
        if not t:
            continue
        if out and not (_STICK.match(t) or (_CJK.match(out[-1][-1]) and _CJK.match(t[0]))):
            out.append(" ")
        out.append(t)
    return "".join(out)


def display_text(tokens):
    """Repair ASR punctuation inside a word only with corroborating lexical evidence."""
    return join_spaced_digits(join_units(tokens))


def interrupted_word(tokens, edge):
    left = tokens[edge - 1]
    stem = left.rstrip("。．.!?、，！？")
    if not stem or left == stem or not _CJK.match(stem[-1]) or not _CJK.match(tokens[edge][0]):
        return False
    # A recognizer can add a full stop inside a name. Require a real
    # dictionary or tokenizer match, not just neighbouring CJK writing.
    start = max(0, edge - 8)
    nearby = tokens[start : edge + 8]
    nearby[edge - 1 - start] = stem
    return boundary_inside_spoken_word(nearby, edge - 1 - start)


def protected_offsets(text, names=()):
    """Character offsets that cut a known expression, including an internal space."""
    blocked = set()
    for match in _PROTECT.finditer(text):
        blocked.update(range(match.start() + 1, match.end()))
    for name in names:
        if not isinstance(name, str) or len(name.strip()) < 2:
            continue
        for m in re.finditer(re.escape(name.strip()), text, re.I):
            blocked.update(range(m.start() + 1, m.end()))
    return blocked


def protected_edges(words, names=()):
    """Evaluate lexical checks once per edge, never once per possible partition."""
    tokens = [w["text"] for w in words]
    text = join_units(tokens)
    offsets = protected_offsets(text, names)
    pos = 0
    blocked = set()
    for edge, (left, right) in enumerate(zip(tokens, tokens[1:]), 1):
        pos = text.index(left, pos) + len(left)
        if (
            pos in offsets
            or _STICK.match(right)
            or interrupted_word(tokens, edge)
            or (left[-1].isdigit() and right[0].isdigit())
            or (left[-1] in "([{「『“" or right[0] in ")]}」』”")
            or unicodedata.combining(right[0])
            or right[0] == "\u200d"
            or left.endswith("\u200d")
            or (_CJK.search(left[-1] + right[0]) and boundary_inside_spoken_word(words, edge - 1))
        ):
            blocked.add(edge)
    return blocked


def _plan(words, first, last, blocked, policy):
    """Minimise overall cost in a speech passage, with bounded lookback."""
    best = {first: 0.0}
    prev = {}
    starts = [first]
    for end in range(first + 1, last + 1):
        if end < last and end in blocked:
            continue
        terminal = words[end - 1]
        penalty = 0.0
        if end < last:
            gap = words[end]["start"] - terminal["end"]
            if gap < -0.001 or terminal["start"] >= words[end]["start"]:
                continue
            # Prefer pauses and clause endings over cuts in uninterrupted speech.
            penalty = max(0.0, 2.2 - 4 * gap)
            if gap < policy.pause:
                if _UNFINISHED.fullmatch(terminal["text"]):
                    penalty += 5
                if _JP_SUFFIX.match(words[end]["text"]):
                    penalty += 4
            if _CLAUSE.search(terminal["text"]) or _END.search(terminal["text"]):
                penalty *= 0.12
            if _CJK.search(terminal["text"][-1] + words[end]["text"][0]) and gap < 0.12:
                penalty += 1.3
        for start in reversed(starts):
            duration = max(0.001, terminal["end"] - words[start]["start"])
            if duration > policy.seconds and end in best:
                break
            phrase = join_units(w["text"] for w in words[start:end])
            size = width(phrase)
            if size > policy.width and end in best and start != starts[-1]:
                # A little overflow can preserve a name or avoid a flash.
                if size > policy.width * 1.25:
                    break
            excess = max(0, size - policy.width)
            overtime = max(0.0, duration - policy.seconds)
            short = max(0.0, 1 - duration / policy.minimum)
            score = (
                best[start]
                + 1
                + penalty
                + 0.8 * (size / policy.width) ** 2
                + (12 + excess**2 if excess else 0)
                + (16 + 4 * overtime**2 if overtime > 0.001 else 0)
                + 35 * short**2
                + max(0.0, len(phrase) / policy.cps - duration) ** 2
            )
            if score < best.get(end, float("inf")):
                best[end], prev[end] = score, start
        starts.append(end)
    ranges = []
    while last > first:
        start = prev[last]
        ranges.append((start, last))
        last = start
    return reversed(ranges)


def ranges(words, policy, names=()):
    if not words:
        return
    blocked = protected_edges(words, names)
    start = 0
    for edge in range(1, len(words)):
        prev, nxt = words[edge - 1], words[edge]
        gap = nxt["start"] - prev["end"]
        if gap < -0.001 or (edge in blocked and gap < 2 * policy.pause):
            continue
        sentence = _END.search(prev["text"])
        new_segment = "segment" in nxt and nxt["segment"] != prev.get("segment")
        if new_segment and gap < 0.1 and "acoustic" in nxt:
            # Quiet speech may be below the activity detector threshold. Do
            # not force a cut through two touching measured tokens.
            new_segment = False
        # A short punctuation-only fragment with continuous speech is a soft
        # boundary. A genuine pause still separates even one-word interjections.
        fragment = prev["end"] - words[start]["start"] < policy.minimum
        if (
            gap >= policy.pause
            or (sentence and not fragment)
            or (new_segment and not (fragment and _JP_SUFFIX.match(nxt["text"])))
        ):
            yield from _plan(words, start, edge, blocked, policy)
            start = edge
    yield from _plan(words, start, len(words), blocked, policy)
