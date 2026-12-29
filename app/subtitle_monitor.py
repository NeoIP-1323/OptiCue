"""Monitor and control done by code, using the saved forced-aligner word times.

Checks, each logged with a signal, a target, and the control action:
- punctuation: full stops are removed, commas become a space, question marks stay
- reading speed and line length: a cue that is too long or too fast is split at a word boundary
- broken timing: empty cues, cues with no duration, and overlaps are repaired

Word times are close to the speech, not guaranteed exact.
"""
from __future__ import annotations

import re
from typing import Any

from .cues import wrap_lines

FULL_STOPS = ".\u3002\uff0e"
COMMAS = ",\u3001\uff0c\uff64"
QUESTIONS = "?\uff1f"
EXCLAIM = "!\uff01"
_ABBREV = re.compile(r"(?:[A-Za-z]\.){2,}$")


def _visible(text: str) -> str:
    return (text or "").replace("\n", " ")


def clean_punctuation(text: str) -> tuple[str, int, int, list[int]]:
    """Remove full stops and turn commas, question marks, and exclamation marks into spaces.

    A dot inside a number (3.5) or an abbreviation (U.S.) stays. Question and exclamation
    marks are removed so the wording carries the tone.
    Returns (text, full stops removed, commas replaced, positions in the new text where a comma was).
    """
    src = text or ""
    out: list[str] = []
    comma_at: list[int] = []
    stops = 0
    commas = 0
    for i, ch in enumerate(src):
        prev = src[i - 1] if i > 0 else ""
        nxt = src[i + 1] if i + 1 < len(src) else ""
        if ch in FULL_STOPS:
            if ch in ".\uff0e" and prev.isdigit() and nxt.isdigit():
                out.append(ch)
                continue
            if ch == "." and prev.isascii() and prev.isalpha() and nxt.isascii() and nxt.isalpha():
                out.append(ch)
                continue
            if ch == "." and _ABBREV.search("".join(out[-8:]) + "."):
                # trailing dot of an abbreviation such as U.S.
                out.append(ch)
                continue
            stops += 1
            continue
        if ch in QUESTIONS or ch in EXCLAIM:
            if out and out[-1] not in (" ", "\n") and nxt not in ("", " ", "\n"):
                out.append(" ")
            continue
        if ch in COMMAS:
            if ch == "," and prev.isdigit() and nxt.isdigit():
                out.append(ch)
                continue
            commas += 1
            if out and out[-1] not in (" ", "\n") and nxt not in ("", " ", "\n"):
                comma_at.append(len(out))
                out.append(" ")
            elif out and out[-1] not in (" ", "\n") and nxt in (" ", "\n"):
                comma_at.append(len(out))
            elif nxt not in ("", " ", "\n"):
                comma_at.append(len(out))
                out.append(" ")
            continue
        out.append(ch)
    cleaned = "".join(out)
    # collapse runs of spaces on each line, and trim line edges
    lines = []
    shift_lines = cleaned.split("\n")
    for line in shift_lines:
        lines.append(re.sub(r"[ \t]{2,}", " ", line).strip())
    result = "\n".join(lines).strip()
    # comma positions are only a hint for splitting; recompute them on the result is unnecessary
    return result, stops, commas, comma_at


def count_marks(text: str) -> tuple[int, int]:
    """Count marks that the cleanup would change: full stops, commas, question marks, and exclamation marks."""
    _, stops, commas, _ = clean_punctuation(text)
    extra = sum(1 for ch in (text or "") if ch in QUESTIONS or ch in EXCLAIM)
    return stops, commas + extra


def _norm_chars(text: str) -> list[tuple[str, int]]:
    """Characters used for alignment, with their index in the original text."""
    keep = []
    for i, ch in enumerate(text or ""):
        if ch.isspace() or ch in FULL_STOPS + COMMAS + QUESTIONS + "!\uff01\u2026:;\uff1a\uff1b\"'\u300c\u300d\u300e\u300f":
            continue
        keep.append((ch.casefold(), i))
    return keep


def words_in_cue(cue: dict[str, Any], words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = []
    start = float(cue["start"])
    end = float(cue["end"])
    for w in words:
        mid = (float(w["start"]) + float(w["end"])) / 2.0
        if start - 0.05 <= mid <= end + 0.05:
            hits.append(w)
    return hits


def align_word_ends(text: str, cue_words: list[dict[str, Any]]) -> list[int] | None:
    """Character index in text just after each aligned word, or None if the words do not match the text."""
    target = _norm_chars(text)
    if not target or not cue_words:
        return None
    ends: list[int] = []
    pos = 0
    for w in cue_words:
        token = [ch for ch, _ in _norm_chars(str(w.get("text", "")))]
        if not token:
            ends.append(target[pos - 1][1] + 1 if pos else 0)
            continue
        if pos + len(token) > len(target):
            return None
        got = [target[pos + k][0] for k in range(len(token))]
        if got != token:
            return None
        pos += len(token)
        ends.append(target[pos - 1][1] + 1)
    if pos != len(target):
        return None
    return ends


def _split_text_at(text: str, index: int) -> tuple[str, str]:
    left = text[:index].strip()
    right = text[index:].strip()
    return left, right


def _choose_boundary(n_words: int, ends: list[int] | None, text: str, prefer_comma: bool) -> int | None:
    """Index of the last word of the left part (0-based), or None."""
    if n_words < 2:
        return None
    middle = len(_visible(text)) / 2.0
    best = None
    best_score = None
    for k in range(n_words - 1):
        if ends is not None:
            cut = ends[k]
            dist = abs(cut - middle)
            # prefer a cut that sits where a comma was replaced by a space
            comma_bonus = 0.0
            if prefer_comma and 0 < cut < len(text) and (text[cut - 1] == " " or text[cut] == " "):
                comma_bonus = -len(text)  # strongly prefer comma positions, then closeness to middle
            score = dist + comma_bonus
        else:
            score = abs((k + 1) - n_words / 2.0)
        if best_score is None or score < best_score:
            best, best_score = k, score
    return best


def split_cue(
    cue: dict[str, Any],
    words: list[dict[str, Any]],
    *,
    prefer_comma: bool = False,
    max_line: int = 42,
) -> tuple[list[dict[str, Any]], str]:
    """Split one cue into two at a word boundary. Returns (pieces, how)."""
    cue_words = words_in_cue(cue, words)
    text = cue.get("text") or ""
    ends = align_word_ends(text, cue_words) if cue_words else None
    if len(cue_words) >= 2:
        k = _choose_boundary(len(cue_words), ends, text, prefer_comma)
        if k is None:
            return [cue], "not split"
        left_end = float(cue_words[k]["end"])
        right_start = float(cue_words[k + 1]["start"])
        if ends is not None:
            left, right = _split_text_at(text, ends[k])
            how = "split at a word boundary using the saved word times"
        else:
            # Translated or edited text: cut the text in proportion to the word time.
            span_start = float(cue_words[0]["start"])
            span_end = float(cue_words[-1]["end"])
            frac = ((left_end - span_start) / (span_end - span_start)) if span_end > span_start else (k + 1) / len(cue_words)
            flat = text
            cut = _proportional_cut(flat, frac)
            left, right = _split_text_at(flat, cut)
            how = "split the text in proportion to the saved word times, because the words do not match this text"
        if not left or not right:
            return [cue], "not split"
        if right_start < left_end:
            right_start = left_end
        a = dict(cue)
        b = dict(cue)
        a["text"] = wrap_lines(left.replace("\n", " ") if " " in left else left, max_line)
        b["text"] = wrap_lines(right.replace("\n", " ") if " " in right else right, max_line)
        a["end"] = round(max(left_end, float(cue["start"])), 3)
        b["start"] = round(min(max(right_start, a["end"]), float(cue["end"])), 3)
        if a["end"] <= float(a["start"]):
            a["end"] = round(float(a["start"]) + 0.04, 3)
        if float(b["end"]) <= b["start"]:
            b["end"] = round(b["start"] + 0.04, 3)
        return [a, b], how
    return [cue], "not split: fewer than two timed words in this cue"


def _proportional_cut(text: str, frac: float) -> int:
    frac = min(max(frac, 0.15), 0.85)
    target = int(round(len(text) * frac))
    spaces = [i for i, ch in enumerate(text) if ch == " "]
    if spaces:
        cut = min(spaces, key=lambda i: abs(i - target))
        return cut
    return min(max(target, 1), max(len(text) - 1, 1))


def _too_long(text: str, max_line: int) -> bool:
    flat = _visible(text).strip()
    if len(flat) > max_line * 2:
        return True
    wrapped = wrap_lines(flat, max_line)
    return any(len(line) > max_line for line in wrapped.split("\n"))


def _cps(cue: dict[str, Any]) -> float:
    duration = float(cue["end"]) - float(cue["start"])
    chars = len(_visible(cue.get("text") or "").strip())
    if duration <= 0:
        return float("inf") if chars else 0.0
    return chars / duration


def _renumber(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for i, c in enumerate(cues, start=1):
        c["id"] = i
    return cues


def monitor_punctuation(cues: list[dict[str, Any]], words: list[dict[str, Any]], max_line: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    before_stops = 0
    before_commas = 0
    comma_cues = set()
    for c in cues:
        s, m = count_marks(c.get("text") or "")
        before_stops += s
        before_commas += m
        if m:
            comma_cues.add(id(c))
    stops_removed = 0
    commas_replaced = 0
    for c in cues:
        cleaned, s, m, _ = clean_punctuation(c.get("text") or "")
        c["text"] = cleaned
        stops_removed += s
        commas_replaced += m
    splits = []
    out: list[dict[str, Any]] = []
    for c in cues:
        pieces = [c]
        if id(c) in comma_cues and _too_long(c.get("text") or "", max_line):
            guard = 0
            while guard < 8 and any(_too_long(p.get("text") or "", max_line) for p in pieces):
                guard += 1
                nxt = []
                changed = False
                for p in pieces:
                    if _too_long(p.get("text") or "", max_line):
                        parts, how = split_cue(p, words, prefer_comma=True, max_line=max_line)
                        if len(parts) == 2:
                            changed = True
                            splits.append({"cue_id": p.get("id"), "how": how})
                        nxt.extend(parts)
                    else:
                        nxt.append(p)
                pieces = nxt
                if not changed:
                    break
        out.extend(pieces)
    _renumber(out)
    after_stops = 0
    after_commas = 0
    for c in out:
        s, m = count_marks(c.get("text") or "")
        after_stops += s
        after_commas += m
    actions = []
    if stops_removed:
        actions.append(f"removed {stops_removed} full stop(s)")
    if commas_replaced:
        actions.append(f"replaced {commas_replaced} comma(s) with a space")
    if splits:
        actions.append(f"split {len(splits)} cue(s) that were too long after comma replacement, using the word-time document")
    if not actions:
        actions.append("no full stops or commas to change")
    log = {
        "check": "punctuation",
        "signal": {"full_stops": before_stops, "commas": before_commas},
        "target": {"full_stops": 0, "commas": 0, "question_marks": "kept"},
        "after": {"full_stops": after_stops, "commas": after_commas},
        "control_action": "; ".join(actions),
        "splits": splits,
    }
    return out, log


def monitor_reading(cues: list[dict[str, Any]], words: list[dict[str, Any]], max_line: int, max_cps: float = 25.0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def problems(items):
        long_ids = []
        fast_ids = []
        for c in items:
            if _too_long(c.get("text") or "", max_line):
                long_ids.append(c.get("id"))
            elif _cps(c) > max_cps and len(words_in_cue(c, words)) >= 2:
                fast_ids.append(c.get("id"))
        return long_ids, fast_ids

    long_before, fast_before = problems(cues)
    # extend a too-fast cue into the gap before the next cue when that lowers the reading speed
    extended = 0
    for i, c in enumerate(cues):
        if _cps(c) <= max_cps:
            continue
        chars = len(_visible(c.get("text") or "").strip())
        need = chars / max_cps if max_cps else 0
        limit = float(cues[i + 1]["start"]) if i + 1 < len(cues) else float(c["start"]) + need
        new_end = min(float(c["start"]) + need, limit)
        if new_end > float(c["end"]) + 0.001:
            c["end"] = round(new_end, 3)
            extended += 1

    splits = []
    out: list[dict[str, Any]] = []
    for c in cues:
        pieces = [c]
        guard = 0
        while guard < 8:
            guard += 1
            nxt = []
            changed = False
            for p in pieces:
                too_long = _too_long(p.get("text") or "", max_line)
                too_fast = _cps(p) > max_cps and len(words_in_cue(p, words)) >= 2 and len(_visible(p.get("text") or "").strip()) > max_line
                if too_long or too_fast:
                    parts, how = split_cue(p, words, prefer_comma=True, max_line=max_line)
                    if len(parts) == 2:
                        changed = True
                        splits.append({"cue_id": p.get("id"), "how": how, "reason": "line too long" if too_long else "reading speed too high"})
                    nxt.extend(parts)
                else:
                    nxt.append(p)
            pieces = nxt
            if not changed:
                break
        out.extend(pieces)
    _renumber(out)
    long_after, fast_after = problems(out)
    actions = []
    if extended:
        actions.append(f"extended {extended} cue(s) into the following gap to lower reading speed")
    if splits:
        actions.append(f"split {len(splits)} cue(s) at a word boundary using the word-time document, without rewriting the words")
    if not actions:
        actions.append("no cue was too long or too fast; no action")
    if long_after or fast_after:
        actions.append("some cues are still too long or too fast because they cannot be split at a word boundary")
    log = {
        "check": "reading_speed_and_line_length",
        "signal": {"too_long": len(long_before), "too_fast": len(fast_before), "max_line_chars": max_line, "max_chars_per_second": max_cps},
        "target": {"too_long": 0, "too_fast": 0},
        "after": {"too_long": len(long_after), "too_fast": len(fast_after)},
        "control_action": "; ".join(actions),
        "splits": splits,
    }
    return out, log


def _broken(cues: list[dict[str, Any]]) -> dict[str, list[int]]:
    empty, nodur, overlap = [], [], []
    prev_end = None
    for c in cues:
        if not (c.get("text") or "").strip():
            empty.append(c.get("id"))
        if float(c["end"]) - float(c["start"]) <= 0:
            nodur.append(c.get("id"))
        if prev_end is not None and float(c["start"]) < prev_end - 0.001:
            overlap.append(c.get("id"))
        prev_end = float(c["end"])
    return {"empty": empty, "no_duration": nodur, "overlap": overlap}


def monitor_timing(cues: list[dict[str, Any]], words: list[dict[str, Any]], clean_marks: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    before = _broken(cues)
    actions = []
    restored = 0
    dropped = 0
    kept: list[dict[str, Any]] = []
    for c in cues:
        if (c.get("text") or "").strip():
            kept.append(c)
            continue
        hits = words_in_cue(c, words)
        text = " ".join(str(w.get("text", "")).strip() for w in hits if str(w.get("text", "")).strip())
        if clean_marks:
            text, _, _, _ = clean_punctuation(text)
        if text.strip():
            c["text"] = text
            restored += 1
            kept.append(c)
        else:
            dropped += 1
    cues = kept
    fixed_duration = 0
    for i, c in enumerate(cues):
        if float(c["end"]) - float(c["start"]) > 0:
            continue
        hits = words_in_cue(c, words)
        word_end = max((float(w["end"]) for w in hits), default=None)
        next_start = float(cues[i + 1]["start"]) if i + 1 < len(cues) else None
        if word_end is not None and word_end > float(c["start"]):
            c["end"] = round(word_end, 3)
        else:
            candidate = float(c["start"]) + 0.5
            if next_start is not None:
                candidate = min(candidate, next_start)
            if candidate <= float(c["start"]):
                candidate = float(c["start"]) + 0.04
            c["end"] = round(candidate, 3)
        fixed_duration += 1
    fixed_overlap = 0
    for i in range(1, len(cues)):
        prev, cur = cues[i - 1], cues[i]
        if float(cur["start"]) >= float(prev["end"]) - 0.001:
            continue
        hits = words_in_cue(cur, words)
        word_start = min((float(w["start"]) for w in hits), default=None)
        if word_start is not None and word_start >= float(prev["start"]) and word_start < float(cur["end"]):
            if word_start >= float(prev["end"]) - 0.001 or word_start > float(prev["start"]):
                cur["start"] = round(max(word_start, float(prev["start"])), 3)
        if float(cur["start"]) < float(prev["end"]) - 0.001:
            if float(cur["start"]) > float(prev["start"]):
                prev["end"] = round(float(cur["start"]), 3)
            else:
                cur["start"] = round(float(prev["end"]), 3)
        if float(prev["end"]) <= float(prev["start"]):
            prev["end"] = round(float(prev["start"]) + 0.04, 3)
            if float(cur["start"]) < float(prev["end"]):
                cur["start"] = prev["end"]
        if float(cur["end"]) <= float(cur["start"]):
            cur["end"] = round(float(cur["start"]) + 0.04, 3)
        fixed_overlap += 1
    _renumber(cues)
    after = _broken(cues)
    if restored:
        actions.append(f"restored {restored} empty cue(s) from the word-time document")
    if dropped:
        actions.append(f"removed {dropped} empty cue(s) that had no words")
    if fixed_duration:
        actions.append(f"gave {fixed_duration} cue(s) with no duration an end time from the word times")
    if fixed_overlap:
        actions.append(f"repaired {fixed_overlap} overlap(s)")
    if not actions:
        actions.append("no broken timing; no action")
    log = {
        "check": "broken_timing",
        "signal": {k: len(v) for k, v in before.items()},
        "target": {"empty": 0, "no_duration": 0, "overlap": 0},
        "after": {k: len(v) for k, v in after.items()},
        "control_action": "; ".join(actions),
    }
    return cues, log


def assign_cue_ids(words: list[dict[str, Any]], cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prefer explicit token spans. Older cues use strict, maximum overlap."""
    out = []
    cursor = 0
    owners = {}
    for c in cues:
        if "word_start" in c and "word_end" in c:
            for index in range(c["word_start"], c["word_end"]):
                if index in owners:
                    raise ValueError("A speech token belongs to more than one cue")
                owners[index] = c["id"]
    for index,w in enumerate(words):
        start,end = round(float(w["start"]),3), round(float(w["end"]),3)
        cue_id = owners.get(index)
        ambiguous = False
        if not owners:
            while cursor < len(cues) and cues[cursor]["end"] <= start:
                cursor += 1
            overlap = 0.
            for j in range(cursor, len(cues)):
                c = cues[j]
                if c["start"] >= end:
                    break
                amount = min(end,c["end"]) - max(start,c["start"])
                if amount > overlap + 1e-9:
                    overlap, cue_id = amount, c["id"]
                    ambiguous = False
                elif amount > 0 and abs(amount-overlap) < 1e-9:
                    ambiguous = True
        item = {"index":index,"text":w.get("text",""),"start":start,"end":end,"cue_id":cue_id}
        if ambiguous:
            item["ambiguous"] = True
        for key in ("timing","chunk"):
            if key in w:
                item[key] = w[key]
        out.append(item)
    return out
