"""Split a delivered cue that is too wide to be one subtitle line.

The existing line-length check counts characters. A full-width character, such as
a Chinese, Japanese, or Korean character, takes about twice the width of a Latin
letter, so a line can be under the character limit and still be too wide for one
line.

Display width counts a full-width character as 2 and any other character as 1.
When a cue's display width is over the one-line limit, it is split into separate
cues. The split keeps the same characters in the same order. A space already in
the line may be a boundary, but the line is not split at every space.

The language model may choose the phrase boundaries. Code accepts that choice
only when the characters are unchanged and every resulting line fits one line.
Otherwise code splits at a space nearest the middle, or at a timed source-word
boundary when the line has no space. Times come from the saved word times.
"""
from __future__ import annotations

import json
import unicodedata
from typing import Any

from .llm import extract_json
from .cues import _join
from .source_align_split import _cue_words

SPLIT_SYSTEM = (
    "Split one subtitle line that is too long to read as a single line. "
    "Keep every character exactly, in the same order. Do not rewrite. "
    "Put each break where one spoken phrase ends and the next begins. "
    "A repeated short reply at the start is its own phrase. "
    "If the line already has spaces, a break may be placed at a space, but not at every space, and never inside a name. "
    "Use as few breaks as needed so no resulting line is still too long. "
    'Reply with JSON only: {"lines": ["...", "..."]}'
)


def display_width(text: str) -> int:
    """Width of one subtitle line. Full-width characters count as 2."""
    width = 0
    for ch in (text or "").replace("\n", " "):
        width += 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
    return width


def _too_wide(text: str, max_line: int) -> bool:
    lines = (text or "").split("\n")
    return any(display_width(line) > max_line for line in lines)


def _nonspace(text: str) -> list[str]:
    return [ch for ch in (text or "") if not ch.isspace()]


def restore_pieces(original: str, lines: list[str]) -> list[str] | None:
    """Map proposed lines back onto the original text, keeping the original spaces."""
    src = (original or "").replace("\n", " ")
    i = 0
    pieces: list[str] = []
    for line in lines:
        want = _nonspace(line)
        if not want:
            return None
        start = i
        got: list[str] = []
        while i < len(src) and len(got) < len(want):
            if not src[i].isspace():
                got.append(src[i])
            i += 1
        if got != want:
            return None
        piece = src[start:i].strip()
        if not piece:
            return None
        pieces.append(piece)
        while i < len(src) and src[i].isspace():
            i += 1
    if src[i:].strip():
        return None
    if len(pieces) < 2:
        return None
    return pieces


def _model_pieces(llm, text: str, max_line: int) -> list[str] | None:
    if llm is None:
        return None
    messages = [
        {"role": "system", "content": SPLIT_SYSTEM},
        {"role": "user", "content": text},
    ]
    try:
        reply = llm.chat(messages, json_mode=True)
        data = extract_json(reply.get("content", ""))
    except Exception:
        return None
    lines = None
    if isinstance(data, dict):
        lines = data.get("lines")
    if not isinstance(lines, list) or len(lines) < 2:
        return None
    cleaned = [str(x) for x in lines if str(x).strip()]
    return restore_pieces(text, cleaned)


def _space_pieces(text: str, max_line: int) -> list[str] | None:
    flat = (text or "").replace("\n", " ").strip()
    if " " not in flat:
        return None
    parts = [p for p in flat.split(" ") if p]
    if len(parts) < 2:
        return None
    # Choose the space nearest the middle, then repeat on any part that is still too wide.
    def split_once(value: str) -> list[str] | None:
        bits = [p for p in value.split(" ") if p]
        if len(bits) < 2:
            return None
        total = display_width(value)
        middle = total / 2.0
        best = None
        best_dist = None
        built = bits[0]
        for i in range(1, len(bits)):
            left = built
            right = " ".join(bits[i:])
            dist = abs(display_width(left) - middle)
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best = (left, right)
            built = built + " " + bits[i]
        if not best or not best[0] or not best[1]:
            return None
        return [best[0], best[1]]

    pending = [flat]
    out: list[str] = []
    guard = 0
    while pending and guard < 20:
        guard += 1
        current = pending.pop(0)
        if display_width(current) <= max_line:
            out.append(current)
            continue
        cut = split_once(current)
        if not cut:
            out.append(current)
            continue
        pending = cut + pending
    if len(out) < 2:
        return None
    return out


def _inside_latin(text: str, index: int) -> bool:
    if index <= 0 or index >= len(text):
        return False
    left, right = text[index - 1], text[index]
    return left.isascii() and left.isalnum() and right.isascii() and right.isalnum()


def _timed_pieces(text: str, cue_words: list[dict[str, Any]], start: float, end: float, max_line: int) -> list[str] | None:
    flat = (text or "").replace("\n", " ").strip()
    if len(flat) < 2:
        return None
    duration = max(end - start, 0.001)
    candidates: list[tuple[float, int]] = []
    for i, w in enumerate(cue_words[:-1]):
        gap = float(cue_words[i + 1]["start"]) - float(w["end"])
        frac = (float(w["end"]) - start) / duration
        if frac <= 0.05 or frac >= 0.95:
            continue
        index = int(round(frac * len(flat)))
        index = max(1, min(len(flat) - 1, index))
        while index < len(flat) - 1 and _inside_latin(flat, index):
            index += 1
        if index <= 0 or index >= len(flat) or _inside_latin(flat, index):
            continue
        candidates.append((gap, index))
    index = None
    if candidates:
        # Prefer the largest pause, then closeness to the middle.
        middle = len(flat) / 2.0
        candidates.sort(key=lambda item: (-item[0], abs(item[1] - middle)))
        index = candidates[0][1]
    if index is None:
        index = len(flat) // 2
        while index < len(flat) - 1 and _inside_latin(flat, index):
            index += 1
        while index > 1 and _inside_latin(flat, index):
            index -= 1
    left, right = flat[:index].strip(), flat[index:].strip()
    if not left or not right:
        return None
    pieces = [left, right]
    # Repeat while a piece is still too wide and can still be cut.
    changed = True
    guard = 0
    while changed and guard < 12:
        guard += 1
        changed = False
        nxt: list[str] = []
        for piece in pieces:
            if display_width(piece) <= max_line or len(piece) < 2:
                nxt.append(piece)
                continue
            cut = len(piece) // 2
            while cut < len(piece) - 1 and _inside_latin(piece, cut):
                cut += 1
            a, b = piece[:cut].strip(), piece[cut:].strip()
            if a and b:
                nxt.extend([a, b])
                changed = True
            else:
                nxt.append(piece)
        pieces = nxt
    return pieces if len(pieces) >= 2 else None


def _boundary_times(cue: dict[str, Any], pieces: list[str], cue_words: list[dict[str, Any]]) -> list[float]:
    start = float(cue["start"])
    end = float(cue["end"])
    total = sum(len(_nonspace(p)) for p in pieces) or 1
    word_ends = [float(w["end"]) for w in cue_words]
    bounds = [start]
    seen = 0
    for piece in pieces[:-1]:
        seen += len(_nonspace(piece))
        target = start + (seen / total) * (end - start)
        chosen = target
        if cue_words:
            pauses = []
            for i, w in enumerate(cue_words[:-1]):
                gap = float(cue_words[i + 1]["start"]) - float(w["end"])
                word_end = float(w["end"])
                if gap >= 0.2 - 1e-6 and start < word_end < end and abs(word_end - target) <= 0.7:
                    pauses.append(word_end)
            inside = [float(w["end"]) for w in cue_words if start < float(w["end"]) < end]
            if pauses:
                chosen = min(pauses, key=lambda t: abs(t - target))
            elif inside:
                chosen = min(inside, key=lambda t: abs(t - target))
        if chosen <= bounds[-1]:
            chosen = min(end, bounds[-1] + 0.04)
        bounds.append(chosen)
    bounds.append(end)
    for i in range(1, len(bounds)):
        if bounds[i] <= bounds[i - 1]:
            bounds[i] = min(end, bounds[i - 1] + 0.04)
    bounds[-1] = end
    return bounds


def _source_for_span(cue: dict[str, Any], words: list[dict[str, Any]], start: float, end: float, first: bool, last: bool) -> str:
    hits = []
    for w in words:
        mid = (float(w["start"]) + float(w["end"])) / 2.0
        if start - 0.001 <= mid <= end + 0.001:
            hits.append(str(w.get("text") or ""))
    if hits:
        return _join(hits)
    source = cue.get("corrected_text") or cue.get("original_text") or ""
    return source if first and last else ""


def _split_one(cue: dict[str, Any], words: list[dict[str, Any]], llm, max_line: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    text = (cue.get("text") or "").replace("\n", " ").strip()
    decision: dict[str, Any] = {
        "cue_id": cue.get("id"),
        "text": text,
        "display_width": display_width(text),
        "one_line_width": max_line,
        "split": False,
    }
    if not _too_wide(cue.get("text") or "", max_line):
        decision["reason"] = "display width fits one line"
        return [cue], decision
    pieces = _model_pieces(llm, text, max_line)
    method = "phrase boundaries chosen by the language model"
    if pieces and any(display_width(p) > max_line for p in pieces):
        # Keep the model's boundaries, then split any part that is still too wide.
        expanded: list[str] = []
        for piece in pieces:
            if display_width(piece) <= max_line:
                expanded.append(piece)
                continue
            extra = _space_pieces(piece, max_line) or _timed_pieces(
                piece, _cue_words(cue, words), float(cue["start"]), float(cue["end"]), max_line
            )
            expanded.extend(extra or [piece])
        pieces = expanded
    if not pieces or len(pieces) < 2 or any(display_width(p) > max_line for p in pieces):
        pieces = _space_pieces(text, max_line)
        method = "space nearest the middle"
    if not pieces or len(pieces) < 2 or any(display_width(p) > max_line for p in pieces):
        pieces = _timed_pieces(text, _cue_words(cue, words), float(cue["start"]), float(cue["end"]), max_line)
        method = "timed source-word boundary"
    if not pieces or len(pieces) < 2:
        decision["reason"] = "too wide for one line, but no safe boundary was found"
        return [cue], decision
    cue_words = _cue_words(cue, words)
    bounds = _boundary_times(cue, pieces, cue_words)
    made = []
    for i, piece in enumerate(pieces):
        item = dict(cue)
        item["start"] = round(bounds[i], 3)
        item["end"] = round(bounds[i + 1], 3)
        item["text"] = piece
        if cue.get("translated_text") is not None:
            item["translated_text"] = piece
        src = _source_for_span(cue, cue_words, bounds[i], bounds[i + 1], i == 0, i == len(pieces) - 1)
        if src:
            item["corrected_text"] = src
            item["original_text"] = src
        made.append(item)
    decision["split"] = True
    decision["method"] = method
    decision["result"] = [{"start": x["start"], "end": x["end"], "text": x["text"], "display_width": display_width(x["text"])} for x in made]
    decision["reason"] = "display width was over one line"
    return made, decision


def split_overwide_cues(
    cues: list[dict[str, Any]],
    words: list[dict[str, Any]],
    llm,
    *,
    max_line: int = 42,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    out: list[dict[str, Any]] = []
    decisions = []
    splits = 0
    checked = 0
    for cue in cues:
        checked += 1
        made, decision = _split_one(cue, words, llm, max_line)
        if decision.get("split"):
            splits += len(made) - 1
            decisions.append(decision)
        elif decision.get("reason") != "display width fits one line":
            decisions.append(decision)
        out.extend(made)
    for i, cue in enumerate(out, start=1):
        cue["id"] = i
    log = {
        "check": "one_line_display_width",
        "signal": {"cues_checked": checked, "splits": splits, "one_line_width": max_line},
        "target": "a delivered cue fits one subtitle line when full-width characters are counted as double width",
        "control_action": (
            f"split {splits} time(s) because a cue was wider than one line"
            if splits else "no cue was wider than one line"
        ),
        "decisions": decisions,
        "after": 0,
    }
    return out, log
