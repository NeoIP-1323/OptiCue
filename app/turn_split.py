"""Split a translated cue at a source pause even when the delivered text has no space.

After translation, timed source words inside a cue can form separate groups because
of a pause of at least 0.2 seconds. When the language model judges that those groups
are separate sentences or turns, the delivered cue is split at the matching phrase
boundary, whether or not the delivered text has a space there.

The model is asked only about cues that still have two or more source groups after
the existing space-based split, and all such cues are judged in one batched call
(split into a few calls only when the batch does not fit). Each resulting piece
takes the start and end of the timed source words of the groups it covers, in order.
Code checks that the returned parts rebuild the delivered cue and follow the source
groups in order; otherwise the cue is left as it is.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .languages import language_name
from .llm import extract_json
from .source_align_split import SHORT_GAP, _cue_words, source_groups

TURN_SYSTEM = (
    "You decide whether one translated subtitle cue should be split into separate cues. "
    "The source words inside the cue are given as numbered groups, in spoken order. Neighbouring groups are "
    "separated by a pause of at least 0.2 seconds. The delivered cue is the translation of those source words, "
    "in {language}. "
    "Split only where a pause separates groups that are separate sentences or separate turns, such as an address "
    "or a call to someone and the remark after it, a short reply, or a change of speaker. "
    "Do not split a pause that is only inside one continuous sentence or phrase spoken as one unit. "
    "Do not split a name from its own honorific or title. "
    "The delivered text may have no space between its phrases. A missing space is not a reason to keep the cue together. "
    "Do not split at every space in the delivered text. "
    "If you split, return the delivered text divided into parts in spoken order, and for each part the numbers of "
    "the source groups it translates. The parts joined together must be the delivered cue, and the groups must "
    "follow the spoken order without going backwards. "
    "Reply with JSON only: {{\"results\": [{{\"cue\": 1, \"split\": true, \"parts\": [{{\"text\": \"...\", \"groups\": [1]}}], "
    "\"reason\": \"...\"}}, {{\"cue\": 2, \"split\": false, \"reason\": \"...\"}}]}}"
)

_STRIP = re.compile(r"\s+")


def _flat(text: str) -> str:
    return _STRIP.sub("", text or "")


def _candidates(cues, words):
    found = []
    for idx, cue in enumerate(cues):
        cue_words = _cue_words(cue, words)
        groups = source_groups(cue_words, SHORT_GAP)
        if len(groups) >= 2 and _flat(cue.get("text") or ""):
            found.append((idx, cue, groups))
    return found


def _ask(llm, items, target):
    system = TURN_SYSTEM.format(language=language_name(target))
    payload = {"cues": items}
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        reply = llm.chat(messages, json_mode=True)
        data = extract_json(reply.get("content", ""))
    except Exception:
        return None
    if isinstance(data, dict):
        results = data.get("results")
        if isinstance(results, list):
            return results
        if "split" in data and len(items) == 1:
            return [dict(data, cue=items[0]["cue"])]
    if isinstance(data, list):
        return data
    return None


def _judge(llm, items, target, calls):
    if not items:
        return {}
    calls.append(len(items))
    results = _ask(llm, items, target)
    if results is None and len(items) > 1:
        mid = len(items) // 2
        out = _judge(llm, items[:mid], target, calls)
        out.update(_judge(llm, items[mid:], target, calls))
        return out
    got = {}
    for r in results or []:
        if isinstance(r, dict):
            try:
                got[int(r.get("cue"))] = r
            except (TypeError, ValueError):
                continue
    return got


def _parts_from_answer(answer, delivered, groups):
    parts = answer.get("parts")
    if not isinstance(parts, list) or len(parts) < 2:
        return None, "fewer than two parts"
    texts = []
    spans = []
    for p in parts:
        if not isinstance(p, dict):
            return None, "part is not an object"
        t = str(p.get("text") or "").strip()
        if not _flat(t):
            return None, "empty part"
        texts.append(t)
        g = p.get("groups")
        nums = []
        if isinstance(g, list):
            for x in g:
                try:
                    nums.append(int(x))
                except (TypeError, ValueError):
                    pass
        elif g is not None:
            try:
                nums.append(int(g))
            except (TypeError, ValueError):
                pass
        spans.append(nums)
    if _flat("".join(texts)) != _flat(delivered):
        return None, "parts do not rebuild the delivered cue"
    n = len(groups)
    if all(spans):
        ranges = []
        for nums in spans:
            a, b = min(nums) - 1, max(nums) - 1
            if a < 0 or b >= n:
                return None, "group number outside the cue"
            ranges.append((a, b))
        for (a1, b1), (a2, b2) in zip(ranges, ranges[1:]):
            if a2 <= b1:
                return None, "parts do not follow the source groups in order"
    elif len(texts) == n:
        ranges = [(k, k) for k in range(n)]
    else:
        return None, "parts do not say which source groups they translate"
    # Each boundary must be a pause of at least 0.2 seconds between source groups.
    for (a1, b1), (a2, b2) in zip(ranges, ranges[1:]):
        if groups[a2]["start"] - groups[b1]["end"] < SHORT_GAP - 1e-6:
            return None, "boundary is not a source pause"
    return list(zip(texts, ranges)), "ok"


def _only_honorific(text: str) -> bool:
    from .japanese import HONORIFICS
    core = re.sub(r"[\s、。，,.!?！？]", "", text or "")
    return bool(core) and core in HONORIFICS


def split_turns_without_space(
    cues: list[dict[str, Any]],
    words: list[dict[str, Any]],
    llm,
    *,
    target: str,
    clean_marks: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cands = _candidates(cues, words)
    items = []
    for k, (idx, cue, groups) in enumerate(cands, start=1):
        items.append({
            "cue": k,
            "source_groups": [{"n": g + 1, "text": grp["text"]} for g, grp in enumerate(groups)],
            "source_cue": cue.get("corrected_text") or cue.get("original_text") or "",
            "delivered_cue": cue.get("text") or "",
        })
    calls: list[int] = []
    answers = _judge(llm, items, target, calls) if items else {}
    by_index = {}
    decisions = []
    splits = 0
    for k, (idx, cue, groups) in enumerate(cands, start=1):
        answer = answers.get(k) or {}
        decision = {
            "cue_id": cue.get("id"),
            "source_groups": [g["text"] for g in groups],
            "delivered_cue": cue.get("text") or "",
            "split": False,
            "reason": str(answer.get("reason") or ("no usable reply" if not answer else "")),
        }
        want = answer.get("split") in (True, "true", "True", 1)
        if want:
            parts, why = _parts_from_answer(answer, cue.get("text") or "", groups)
            if parts is None:
                decision["reason"] = (decision["reason"] + "; split rejected: " + why).strip("; ")
            else:
                bad = False
                for _, (a, b) in parts:
                    if _only_honorific("".join(g["text"] for g in groups[a : b + 1])):
                        bad = True
                if bad:
                    decision["reason"] = (decision["reason"] + "; split rejected because one source part would be only an honorific").strip("; ")
                else:
                    by_index[idx] = parts
                    decision["split"] = True
        decisions.append(decision)
    out = []
    for idx, cue in enumerate(cues):
        parts = by_index.get(idx)
        if not parts:
            out.append(cue)
            continue
        groups = source_groups(_cue_words(cue, words), SHORT_GAP)
        made = []
        for k, (text, (a, b)) in enumerate(parts):
            item = dict(cue)
            start = groups[a]["start"]
            end = groups[b]["end"]
            if k == 0:
                start = min(float(cue["start"]), start) if a == 0 else start
                start = max(start, float(cue["start"])) if a == 0 else start
            if k == len(parts) - 1:
                end = max(float(cue["end"]), end) if b == len(groups) - 1 else max(end, groups[-1]["end"]) if b < len(groups) - 1 and False else end
            if end <= start:
                end = start + 0.04
            item["start"] = round(start, 3)
            item["end"] = round(end, 3)
            if clean_marks:
                from .subtitle_monitor import clean_punctuation
                text, _, _, _ = clean_punctuation(text)
            item["text"] = text
            item["translated_text"] = text
            src = "".join(g["text"] for g in groups[a : b + 1])
            if k == 0 and a > 0:
                src = "".join(g["text"] for g in groups[0 : b + 1])
            if k == len(parts) - 1 and b < len(groups) - 1:
                src = src + "".join(g["text"] for g in groups[b + 1 :])
            item["corrected_text"] = src
            item["original_text"] = src
            made.append(item)
        for left, right in zip(made, made[1:]):
            if float(right["start"]) < float(left["end"]):
                right["start"] = left["end"]
        splits += len(made) - 1
        out.extend(made)
    for i, c in enumerate(out, start=1):
        c["id"] = i
    log = {
        "check": "source_turn_split_without_space",
        "signal": {"cues_with_source_groups": len(cands), "model_calls": len(calls)},
        "target": "split a translated cue where a source pause of at least 0.2 seconds separates sentences or turns, even when the delivered text has no space",
        "control_action": (
            f"split translated cues {splits} time(s) at a source pause after the AI judged the source groups to be separate sentences or turns"
            if splits else "no translated cue was split at a source pause between separate sentences or turns"
        ),
        "decisions": decisions,
        "after": 0,
    }
    return out, log
