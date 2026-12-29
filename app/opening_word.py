"""Keep the spoken meaning of a short opening word that a translation replaced with a copula.

A short hiragana word spoken as its own opening, separated by a pause from the words
after it, is a reaction or a call. When the delivered Chinese line starts with a
copula that the source does not say, and the rest of the line is the rest of the
source, the copula is replaced by the translation of that opening word.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .llm import extract_json

_HIRAGANA_OPENING = re.compile(r"^[\u3041-\u3096]{1,3}$")
_COPULA = "是"
_SOURCE_COPULA = ("だ", "です", "である", "じゃ", "では")
_PAUSE = 0.2

_SYSTEM = (
    "You translate one short Japanese word that is spoken as its own opening before a pause, at the start of a turn. "
    "In speech such an opening is a reaction or a call to the person addressed, not a statement about what something is. "
    "Write only the {language} word that a subtitle would use for that spoken opening. Do not include the words that follow it. "
    'Reply with JSON only: {"translation": "..."}'
)


def _chinese_target(target: str | None) -> bool:
    code = (target or "").lower()
    return code.startswith("zh") or code in {"yue", "zh-hant", "zh-hans"}


def _language_name(target: str | None) -> str:
    from .languages import language_name
    return language_name(target or "")


def _cue_words(cue: dict[str, Any], words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if "word_start" in cue and "word_end" in cue:
        return words[cue["word_start"]:cue["word_end"]]
    start = float(cue["start"])
    end = float(cue["end"])
    kept = []
    for w in words:
        mid = (float(w["start"]) + float(w["end"])) / 2.0
        if start - 0.001 <= mid <= end + 0.001:
            kept.append(w)
    return kept


def _opening_group(cue_words: list[dict[str, Any]]) -> str:
    if len(cue_words) < 2:
        return ""
    first = str(cue_words[0].get("text") or "").strip()
    if not _HIRAGANA_OPENING.match(first):
        return ""
    gap = float(cue_words[1]["start"]) - float(cue_words[0]["end"])
    if gap < _PAUSE - 1e-6:
        return ""
    return first


def _translate_opening(llm, opening: str, target: str) -> str:
    system = _SYSTEM.replace("{language}", _language_name(target))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps({"opening_word": opening}, ensure_ascii=False)},
    ]
    try:
        reply = llm.chat(messages, json_mode=True)
        data = extract_json(reply.get("content", ""))
    except Exception:
        return ""
    text = ""
    if isinstance(data, dict):
        text = str(data.get("translation") or "")
    text = re.sub(r"[\s、。，,.!?！？]+", "", text)
    if not text or len(text) > 4 or _COPULA in text:
        return ""
    if re.search(r"[\u3040-\u30ff]", text):
        return ""
    return text


def fix_opening_copula(
    cues: list[dict[str, Any]],
    words: list[dict[str, Any]],
    llm,
    target: str | None,
) -> list[dict[str, Any]]:
    changes = []
    if not _chinese_target(target) or llm is None:
        return changes
    cache: dict[str, str] = {}
    for cue in cues:
        source = str(cue.get("corrected_text") or cue.get("original_text") or "")
        text = str(cue.get("text") or "")
        if not source or not text.startswith(_COPULA):
            continue
        if any(source.startswith(c) for c in _SOURCE_COPULA):
            continue
        opening = _opening_group(_cue_words(cue, words))
        if not opening or not source.startswith(opening):
            continue
        rest_source = source[len(opening):].strip()
        rest_text = text[len(_COPULA):].lstrip()
        if not rest_source or not rest_text:
            continue
        if opening not in cache:
            cache[opening] = _translate_opening(llm, opening, target or "")
        rendered = cache[opening]
        if not rendered or rendered == _COPULA:
            continue
        new_text = rendered + " " + rest_text
        if new_text == text:
            continue
        cue["text"] = new_text
        if "translated_text" in cue:
            cue["translated_text"] = new_text
        changes.append({
            "cue_id": cue.get("id"),
            "original": text,
            "corrected": new_text,
            "opening": opening,
        })
    return changes
