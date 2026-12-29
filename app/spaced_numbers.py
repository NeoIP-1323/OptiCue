"""Normalize clear grouped numbers without joining scores, lists or dates."""

from __future__ import annotations

import re
from typing import Any

_D = "0-9\uff10-\uff19"
_SPACE = "[ \u00a0\u202f\u3000]+"
_SPACED_RUN = re.compile(rf"[{_D}]+(?:{_SPACE}[{_D}]+)+")
_UNIT = re.compile(
    r"^\s*(?:[%％°年月日週周天時时分秒歲岁米元圓円人個个回件本台次倍년월일분초]|公里|公斤|小時|小时"
    r"|(?:years?|months?|days?|weeks?|hours?|minutes?|seconds?|percent|km|kg|cm|mm|mg|mph)\b)",
    re.I,
)

_FW = str.maketrans("\uff10\uff11\uff12\uff13\uff14\uff15\uff16\uff17\uff18\uff19", "0123456789")

_CN_DIGIT = {
    "\u96f6": 0,
    "\u3007": 0,
    "\u4e00": 1,
    "\u4e8c": 2,
    "\u5169": 2,
    "\u4e24": 2,
    "\u4e09": 3,
    "\u56db": 4,
    "\u4e94": 5,
    "\u516d": 6,
    "\u4e03": 7,
    "\u516b": 8,
    "\u4e5d": 9,
}
_CN_UNIT = {"\u5341": 10, "\u767e": 100, "\u5343": 1000, "\u842c": 10000, "\u4e07": 10000}
_CN_CHARS = "".join(_CN_DIGIT) + "".join(_CN_UNIT)
_CN_RUN = re.compile(rf"[{_CN_CHARS}]+")
_ARABIC = re.compile(rf"[{_D}]+(?:[.,][{_D}]+)?")
_HALF = "\u534a"


def _grouped(match: re.Match) -> str:
    """Require thousands groups or isolated digits followed by a unit."""
    raw = match.group()
    parts = raw.split()
    before, after = match.string[: match.start()], match.string[match.end() :]
    if re.search(r"(?:\d[.,:/-]|[A-Za-z_])$", before) or re.match(r"[.,:/-]\d", after):
        return raw
    thousands = len(parts[0]) <= 3 and all(len(part) == 3 for part in parts[1:])
    measured = all(len(part) == 1 for part in parts) and _UNIT.match(after)
    if thousands or measured:
        return "".join(parts)
    return raw


def join_spaced_digits(text: str) -> str:
    """Leave ambiguous sequences unchanged for contextual translation and review."""
    return _SPACED_RUN.sub(_grouped, text) if text else text


def spaced_numbers(text: str) -> list[str]:
    """Only return numbers for which the surrounding text justified joining."""
    out = []
    for m in _SPACED_RUN.finditer(text or ""):
        grouped = _grouped(m)
        if grouped != m.group():
            out.append(grouped.translate(_FW))
    return out


def _cn_value(s: str) -> int | None:
    if not s:
        return None
    # Plain digit-by-digit reading, such as a year written character by character.
    if all(ch in _CN_DIGIT for ch in s) and len(s) > 1 and not any(ch in _CN_UNIT for ch in s):
        return int("".join(str(_CN_DIGIT[ch]) for ch in s))
    total = 0
    section = 0
    number = 0
    seen = False
    for ch in s:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
            seen = True
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            seen = True
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                section += (number if number else 1) * unit
            number = 0
        else:
            return None
    if not seen:
        return None
    return total + section + number


def _delivered_numbers(text: str) -> tuple[list[dict[str, Any]], str]:
    """Numbers written in the delivered text, with their spans. A following half is included."""
    found = []
    joined = join_spaced_digits(text or "")
    for m in _ARABIC.finditer(joined):
        raw = m.group(0).translate(_FW)
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        found.append({"start": m.start(), "end": m.end(), "value": value, "text": m.group(0)})
    for m in _CN_RUN.finditer(joined):
        value = _cn_value(m.group(0))
        if value is None:
            continue
        end = m.end()
        half = False
        # A half can follow the number directly or after one unit character.
        tail = joined[end : end + 2]
        if tail.startswith(_HALF):
            half = True
            end += 1
        elif len(tail) == 2 and tail[1] == _HALF and not tail[0].isdigit():
            half = True
            end += 2
        unit = joined[m.end() : end - 1] if half and end - m.end() == 2 else ""
        found.append(
            {
                "start": m.start(),
                "end": end,
                "value": value + (0.5 if half else 0.0),
                "text": joined[m.start() : end],
                "half": half,
                "unit": unit,
            }
        )
    found.sort(key=lambda x: x["start"])
    return found, joined


def correct_spaced_number(source: str, delivered: str) -> tuple[str, str | None]:
    """Repair a spurious decimal in the same digit sequence, never substitute an unrelated quantity."""
    wants = spaced_numbers(source)
    if len(wants) != 1 or not delivered or len(_ARABIC.findall(join_spaced_digits(source))) != 1:
        return delivered, None
    if any(re.search(r"[+\-−負负]|(?:minus|negative)\b", text, re.I) for text in (source, delivered)):
        return delivered, None
    want = wants[0]
    try:
        want_value = float(want)
    except ValueError:
        return delivered, None
    found, joined = _delivered_numbers(delivered)
    if any(abs(f["value"] - want_value) < 1e-9 for f in found):
        return delivered, None
    if len(found) != 1:
        return delivered, None
    f = found[0]
    digits = f["text"].translate(_FW)
    if not (re.fullmatch(r"\d+[.,]\d+", digits) and re.sub(r"[.,]", "", digits) == want):
        if not (f.get("half") and str(f["value"]).replace(".", "") == want):
            return delivered, None
    fixed = joined[: f["start"]] + want + (f.get("unit") or "") + joined[f["end"] :]
    if fixed == delivered:
        return delivered, None
    return fixed, f"restored grouped source digits {want} after the translation introduced a decimal"


def correct_cues_spaced_numbers(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    changes = []
    for c in cues:
        source = c.get("corrected_text") or c.get("original_text") or ""
        text = c.get("text") or ""
        fixed, note = correct_spaced_number(source, text)
        if note:
            changes.append({"cue_id": c.get("id"), "original": text, "corrected": fixed, "reason": note})
            c["text"] = fixed
            if c.get("translated_text") is not None:
                c["translated_text"] = fixed
    return changes
