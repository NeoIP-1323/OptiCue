"""Reconsider width-driven speech cuts after the final translation is known."""

from __future__ import annotations

import re

from .segmentation import Policy, join_units, width
from .subtitle_monitor import clean_punctuation


# Positive evidence that a phrase is unfinished. A comma on its own is not
# enough to join two speakers, and terminal punctuation always wins.
_DEPENDENT_END = re.compile(
    r"(?:や|を|および|または|及び|ならびに|以及|或者|"
    r"\b(?:the|an|a|of|and|or|to|for|with|from|by))\s*[,、，]?$", re.I
)
_CONTINUATION = re.compile(
    r"^(?:還有|还有|以及|或者|並且|并且|および|または|(?:and|or|including)\b)", re.I
)
_END = re.compile(r"""[.!?。！？…]["'’”）)」』]*$""")
_TURN = re.compile(r"""^(?:[-‐‑–—「『“"♪♫]|[^:：]{1,18}[:：])""")
_ID_LISTS = {"cue_ids", "unresolved_ids", "unresolved_batch_ids", "failed_batch_ids", "corrected_ids"}


def remap_diagnostic(value, mapping, field=""):
    """Map review findings to final editor IDs, preserving all per-mention records.

    Coverage counts describe work performed before reflow. A list of affected
    lines may shrink, but two distinct issues on the same line must survive.
    """
    if isinstance(value, dict):
        return {key: remap_diagnostic(item, mapping, key) for key, item in value.items()}
    if isinstance(value, list):
        if field in _ID_LISTS and all(type(x) is int for x in value):
            return list(dict.fromkeys(mapping.get(x, x) for x in value))
        return [remap_diagnostic(item, mapping, field) for item in value]
    if field == "cue_id" and type(value) is int:
        return mapping.get(value, value)
    return value


def _continuous(left, right, words, policy):
    """Measure word gaps before any padding for brief cues."""
    edge = left.get("word_end")
    if not edge or edge != right.get("word_start") or edge >= len(words):
        return False
    if not 0 <= left.get("word_start", -1) < edge < right.get("word_end", -1) <= len(words):
        return False
    before, after = words[edge - 1], words[edge]
    if any(w.get("timing") == "estimated" for w in (before, after)):
        return False
    if any(before.get(key) != after.get(key) for key in ("segment", "chunk", "speaker")):
        return False
    gap = after["start"] - before["end"]
    return -0.001 <= gap < min(0.20, policy.pause)


def _join_pair(left, right, words, policy, clean_marks):
    if not _continuous(left, right, words, policy):
        return None
    duration = round(right["end"] - left["start"], 3)
    if not policy.minimum <= duration <= policy.seconds:
        return None
    pair = (left, right)
    src = [(c.get("original_text") or "").strip() for c in pair]
    parts = [(c.get("corrected_text") or raw).strip() for c, raw in zip(pair, src)]
    dst = [(c.get("text") or "").strip() for c in pair]
    if not all(src + parts + dst) or any(_END.search(a) or _TURN.match(b) for a, b in (src, parts, dst)):
        return None
    if not any(_DEPENDENT_END.search(a) or _CONTINUATION.match(b) for a, b in (parts, dst)):
        return None
    original = join_units(src)
    if width(original) <= policy.width:
        return None  # The cut was not necessary for source width.
    # Keep both tracks paired in the editor. Permit at most two natural
    # display rows of source text, never inserting an explicit line break.
    corrected = join_units(parts)
    if any(width(s) > policy.width for s in parts) or width(corrected) > 2 * policy.width:
        return None
    translated = join_units(dst)
    display = (clean_punctuation(translated)[0] or translated) if clean_marks else translated
    if width(display) > policy.width or max(len(display), len(corrected)) / duration > policy.cps:
        return None
    # Preserve the two contexts for final glossary checks only. A correct
    # spelling in the neighbouring fragment cannot clear an earlier error.
    return dict(left, original_text=original, corrected_text=corrected, text=translated,
                translated_text=translated, end=right["end"], word_end=right["word_end"],
                _translation_parts=tuple(zip(src, parts, dst)))


def reflow_translations(cues, words, policy: Policy, logs, *, clean_marks=False) -> dict[int, int]:
    """Combine adjacent, dependent translated fragments without inventing word times.

    Only call on generated speech, after all model passes. The caller excludes
    portrait media where the configured width already budgets two rows.
    """
    if not words or len(cues) < 2:
        return {}
    merged, joins, mapping = [], [], {}
    i = 0
    while i < len(cues):
        cue = cues[i]
        first, final = cue["id"], len(merged) + 1
        mapping[first] = final
        if i + 1 < len(cues):
            other = cues[i + 1]
            joined = _join_pair(cue, other, words, policy, clean_marks)
            if joined is not None:
                cue = joined
                mapping[other["id"]] = final
                joins.append({"cue_id": final, "input_ids": [first, other["id"]]})
                i += 1
        merged.append(cue)
        i += 1
    if not joins:
        return {}
    for final, cue in enumerate(merged, 1):
        cue["id"] = final
    logs[:] = remap_diagnostic(logs, mapping)
    logs.append({
        "check": "translation_reflow",
        "signal": {"input_cues": len(cues), "output_cues": len(merged), "joined_pairs": len(joins)},
        "joins": joins,
        "control_action": "Rejoined dependent speech fragments that fit the translated line",
    })
    cues[:] = merged
    return mapping
