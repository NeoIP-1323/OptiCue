"""Cue builder: groups timed words into subtitle cues."""

from __future__ import annotations

import re
from typing import Any

from .segmentation import Policy, join_units, ranges, interrupted_word, display_text


def _join(words: list[str]) -> str:
    return join_units(words)


def wrap_lines(text: str, max_line: int) -> str:
    """Wrap text into at most two balanced lines when it is longer than max_line."""
    if len(text) <= max_line or "\n" in text:
        return text
    if " " in text:
        parts = text.split(" ")
        best, best_diff = None, None
        for i in range(1, len(parts)):
            a, b = " ".join(parts[:i]), " ".join(parts[i:])
            diff = abs(len(a) - len(b))
            if best_diff is None or diff < best_diff:
                best, best_diff = (a, b), diff
        if best:
            return best[0] + "\n" + best[1]
    mid = len(text) // 2
    return text[:mid] + "\n" + text[mid:]


def build_cues(
    words: list[dict[str, Any]],
    *,
    max_line: int = 42,
    max_lines: int = 2,
    max_seconds: float = 7.0,
    pause_seconds: float = 0.7,
    min_seconds: float = 1.0,
    minimum: float = 0.5,
    protected_names=(),
    max_cps: float = 25.0,
) -> list[dict[str, Any]]:
    """Group words (text, start, end) by pauses, sentence ends, length, and duration."""
    clean = []
    for w in words:
        text = str(w.get("text", "")).strip()
        if not text:
            continue
        start = float(w.get("start", 0.0))
        end = float(w.get("end", start))
        item = {"text": text, "start": start, "end": max(end, start)}
        if "segment" in w:
            if "acoustic" in w:
                item["acoustic"] = True
            item["segment"] = w["segment"]
            item["segment_start"] = float(w.get("segment_start", start))
            item["segment_end"] = float(w.get("segment_end", end))
        clean.append(item)
    cues: list[dict[str, Any]] = []
    policy = Policy(max_line, max_seconds, pause_seconds, minimum, max_cps)
    for start, stop in ranges(clean, policy, protected_names):
        current = clean[start:stop]
        tokens = [w["text"] for w in current]
        for i in range(1, len(tokens)):
            if interrupted_word(tokens, i):
                tokens[i - 1] = tokens[i - 1].rstrip("。．.!?、，！？")
        text = display_text(tokens)
        cue = {
            "start": current[0]["start"],
            "end": max(w["end"] for w in current),
            "text": text,
            "word_start": start,
            "word_end": stop,
        }
        # Segment boundaries are valid only when this cue owns the whole stretch.
        segment = current[0].get("segment")
        if (
            segment is not None
            and all(w.get("segment") == segment for w in current)
            and (not start or clean[start - 1].get("segment") != segment)
            and (stop == len(clean) or clean[stop].get("segment") != segment)
        ):
            cue["start"] = current[0]["segment_start"]
            cue["end"] = max(current[-1]["segment_end"], cue["start"])
        cues.append(cue)

    # Extend very short cues a little, without overlapping the next cue.
    for i, c in enumerate(cues):
        if c["end"] - c["start"] < min_seconds:
            limit_end = cues[i + 1]["start"] if i + 1 < len(cues) else c["start"] + min_seconds
            c["end"] = max(c["end"], min(c["start"] + min_seconds, limit_end))
        c["start"] = round(c["start"], 3)
        c["end"] = round(c["end"], 3)
    for i, c in enumerate(cues, start=1):
        c["id"] = i
    return cues


def words_from_text(text: str, duration: float) -> list[dict[str, Any]]:
    """Fallback when the speech step returns text without word timestamps: spread words over the duration."""
    tokens = [t for t in re.split(r"\s+", text.strip()) if t]
    if not tokens:
        return []
    step = duration / len(tokens) if duration > 0 else 0.5
    return [
        {"text": t, "start": round(i * step, 3), "end": round((i + 1) * step, 3)}
        for i, t in enumerate(tokens)
    ]
