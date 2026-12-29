"""Timing guard: the model returns text only; cue ids, timestamps, and line breaks stay as built."""
from __future__ import annotations

from typing import Any


class TimingGuardError(ValueError):
    pass


def check_ids(expected_ids: list[int], returned_ids: list[Any]) -> None:
    """Reject a reply if any cue id is missing, repeated, or unknown."""
    ints: list[int] = []
    for r in returned_ids:
        try:
            ints.append(int(r))
        except (TypeError, ValueError):
            raise TimingGuardError(f"invalid cue id {r!r}")
    if len(ints) != len(set(ints)):
        dup = sorted({i for i in ints if ints.count(i) > 1})
        raise TimingGuardError(f"repeated cue id(s): {dup}")
    missing = [i for i in expected_ids if i not in ints]
    if missing:
        raise TimingGuardError(f"missing cue id(s): {missing}")
    extra = [i for i in ints if i not in expected_ids]
    if extra:
        raise TimingGuardError(f"unknown cue id(s): {extra}")


def restore_line_breaks(original: str, new_text: str) -> str:
    """Keep the original number and placement of line breaks."""
    new_text = (new_text or "").replace("\r\n", "\n").strip()
    lines = original.split("\n")
    if len(lines) <= 1:
        return " ".join(p for p in new_text.split("\n") if p.strip()) if "\n" in new_text else new_text
    flat = " ".join(p.strip() for p in new_text.split("\n") if p.strip())
    if "\n" in new_text and len([p for p in new_text.split("\n") if p.strip()]) == len(lines):
        return "\n".join(p.strip() for p in new_text.split("\n") if p.strip())
    # Place breaks proportionally to the original line lengths, at word boundaries when possible.
    total_orig = sum(len(l) for l in lines) or 1
    out_lines: list[str] = []
    remaining = flat
    consumed = 0
    for idx, line in enumerate(lines[:-1]):
        consumed += len(line)
        target = round(len(flat) * consumed / total_orig)
        if " " in remaining:
            positions = [m for m in range(len(remaining)) if remaining[m] == " "]
            cut = min(positions, key=lambda p: abs(p - target)) if positions else target
            out_lines.append(remaining[:cut].strip())
            remaining = remaining[cut:].strip()
        else:
            cut = min(max(target, 1), max(len(remaining) - 1, 1))
            out_lines.append(remaining[:cut])
            remaining = remaining[cut:]
    out_lines.append(remaining.strip())
    return "\n".join(out_lines)


def apply_guard(
    window_cues: list[dict[str, Any]],
    replies: list[dict[str, Any]],
) -> dict[int, str]:
    """Validate ids and return guarded text per cue id. Raises TimingGuardError on a bad reply."""
    expected = [c["id"] for c in window_cues]
    check_ids(expected, [r.get("id") for r in replies])
    by_id = {int(r["id"]): r for r in replies}
    guarded: dict[int, str] = {}
    for cue in window_cues:
        text = by_id[cue["id"]].get("text")
        if text is None or not str(text).strip():
            text = cue["text"]
        guarded[cue["id"]] = restore_line_breaks(cue["text"], str(text))
    return guarded
