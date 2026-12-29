"""Split a cue when a long pause inside it separates two sentences or speakers.

Code finds the pause from the saved word times. The language model decides whether
the parts are separate sentences, including a change of speaker. A pause inside one
sentence or one name is left unsplit.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .llm import extract_json
from .subtitle_monitor import words_in_cue
from .word_boundary import boundary_inside_spoken_word

PAUSE_SECONDS = 0.7

SYSTEM = (
    "You decide whether one subtitle cue should be split into two cues at a pause inside it. "
    "Judge the source words before the pause and the source words after it. The delivered cue may be a translation of those source words. "
    "Split when the long pause separates two parts that are each a subtitle turn: a sentence, an address, a call to someone, a short reply, or a remark, "
    "including when a different speaker starts after the pause. "
    "An address, such as a name with its honorific or title, can be its own subtitle cue even when it is not a grammatically complete sentence, "
    "and the greeting or remark that follows it after a long pause can be the next cue. Do not refuse such a split only because the address is a fragment of one sentence. "
    "Do not require both sides to be complete grammatical sentences. "
    "Do not split a name from its own honorific or title. A name followed only by its honorific is still one address. "
    "Do not split a pause that is only inside one continuous sentence or phrase spoken as one unit. "
    "Do not split when one side would be a stray fragment of the same word or sentence, such as a leftover syllable, or only an interjection attached to the sentence after it. "
    "A long pause alone is not enough. "
    "If you split, give the delivered text of each part as left and right, and the source text of each part as source_left and source_right. "
    "The two source parts together must be the source cue, split where the pause is, and neither source part may be only an honorific. "
    "Reply with JSON only: {\"split\": true, \"reason\": \"...\", \"left\": \"...\", \"right\": \"...\", \"source_left\": \"...\", \"source_right\": \"...\"} "
    "or {\"split\": false, \"reason\": \"...\"}."
)


def _cue_words(cue: dict[str, Any], words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = words_in_cue(cue, words)
    # A word on the boundary can belong to the next cue. Keep words whose text is in this cue when possible.
    text = " ".join([cue.get("original_text") or "", cue.get("corrected_text") or "", cue.get("text") or ""]).replace(" ", "")
    if not text:
        return hits
    kept = []
    for w in hits:
        token = re.sub(r"[\s、。，,.!?！？]", "", str(w.get("text") or ""))
        if not token or token in text or token.casefold() in text.casefold():
            kept.append(w)
    return kept or hits


def pauses_in_cue(cue: dict[str, Any], words: list[dict[str, Any]], pause_seconds: float = PAUSE_SECONDS) -> list[dict[str, Any]]:
    cue_words = _cue_words(cue, words)
    found = []
    for i in range(len(cue_words) - 1):
        gap = float(cue_words[i + 1]["start"]) - float(cue_words[i]["end"])
        if gap >= pause_seconds and not boundary_inside_spoken_word(cue_words, i):
            found.append({
                "after_index": i,
                "gap": round(gap, 3),
                "left_words": cue_words[: i + 1],
                "right_words": cue_words[i + 1 :],
                "left_end": float(cue_words[i]["end"]),
                "right_start": float(cue_words[i + 1]["start"]),
            })
    return found


def _join(words: list[dict[str, Any]]) -> str:
    return "".join(str(w.get("text") or "") for w in words)


def _norm(text: str) -> str:
    return re.sub(r"[\s、。，,.!?！？]", "", text or "")


def _parts_cover(original: str, left: str, right: str) -> bool:
    if not left.strip() or not right.strip():
        return False
    joined = _norm(left) + _norm(right)
    base = _norm(original)
    if not base:
        return False
    if joined == base:
        return True
    # Allow small punctuation differences, but not a rewrite.
    return abs(len(joined) - len(base)) <= 2 and (joined in base or base in joined or _similar(joined, base))


def _similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    common = sum(1 for ch in a if ch in b)
    return common / max(len(a), len(b)) >= 0.8


def _ask(llm, payload: dict[str, Any]) -> dict[str, Any] | None:
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        reply = llm.chat(messages, json_mode=True)
        data = extract_json(reply.get("content", ""))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _only_honorific(text: str) -> bool:
    from .japanese import HONORIFICS
    core = _norm(text)
    return bool(core) and core in HONORIFICS


def _stray_fragment(pause: dict[str, Any]) -> bool:
    """One side of the pause is too small to be a turn of its own, or the next word is a leftover piece."""
    left_len = len(_norm(_join(pause["left_words"])))
    right_len = len(_norm(_join(pause["right_words"])))
    right_first = str(pause["right_words"][0].get("text") or "")
    continuation = len(_norm(right_first)) <= 1 and any(ch in right_first for ch in ",、，")
    return left_len < 2 or right_len < 2 or continuation


def _source_parts(piece, pause, answer):
    """Split the source subtitle at the pause, keeping corrected names."""
    source = piece.get("corrected_text") or piece.get("original_text") or piece.get("text") or ""
    left = str(answer.get("source_left") or "").strip()
    right = str(answer.get("source_right") or "").strip()
    if _parts_cover(source, left, right) and _norm(left) + _norm(right) == _norm(source):
        return left, right
    from .subtitle_monitor import align_word_ends
    words = list(pause["left_words"]) + list(pause["right_words"])
    ends = align_word_ends(source, words)
    k = len(pause["left_words"]) - 1
    if ends is not None and 0 <= k < len(ends):
        cut = ends[k]
        a, b = source[:cut].strip(), source[cut:].strip()
        if a and b:
            return a, b
    flat = source.replace("\n", " ")
    spaces = [i for i, ch in enumerate(flat) if ch == " "]
    if spaces:
        frac = len(pause["left_words"]) / max(1, len(words))
        target = int(round(len(flat) * frac))
        cut = min(spaces, key=lambda i: abs(i - target))
        a, b = flat[:cut].strip(), flat[cut:].strip()
        if a and b:
            return a, b
    return _join(pause["left_words"]), _join(pause["right_words"])


def split_paused_cues(
    cues: list[dict[str, Any]],
    words: list[dict[str, Any]],
    llm,
    *,
    translation_made: bool,
    clean_marks: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return cues after AI-judged pause splits, plus a monitor log."""
    candidates = []
    decisions = []
    out: list[dict[str, Any]] = []
    splits = 0
    for cue in cues:
        pieces = [cue]
        pauses = pauses_in_cue(cue, words)
        if pauses:
            candidates.append({
                "cue_id": cue.get("id"),
                "pauses": [{"gap_seconds": p["gap"], "before": _join(p["left_words"]), "after": _join(p["right_words"])} for p in pauses],
            })
        # Judge the longest pause first, then continue on the pieces if needed.
        guard = 0
        while guard < 4:
            guard += 1
            changed = False
            nxt: list[dict[str, Any]] = []
            for piece in pieces:
                piece_pauses = pauses_in_cue(piece, words)
                if not piece_pauses:
                    nxt.append(piece)
                    continue
                pause = max(piece_pauses, key=lambda p: p["gap"])
                source_text = piece.get("corrected_text") or piece.get("original_text") or ""
                delivered = piece.get("text") or ""
                payload = {
                    "pause_seconds": pause["gap"],
                    "words_before_pause": _join(pause["left_words"]),
                    "words_after_pause": _join(pause["right_words"]),
                    "source_cue": source_text,
                    "delivered_cue": delivered,
                    "delivered_is_translation": bool(translation_made),
                }
                answer = _ask(llm, payload) or {}
                want = answer.get("split") in (True, "true", "True", 1)
                left = str(answer.get("left") or "").strip()
                right = str(answer.get("right") or "").strip()
                decision = {
                    "cue_id": piece.get("id"),
                    "gap_seconds": pause["gap"],
                    "before": payload["words_before_pause"],
                    "after": payload["words_after_pause"],
                    "split": False,
                    "reason": str(answer.get("reason") or ("no usable reply" if not answer else "")),
                }
                if want and translation_made:
                    if not _parts_cover(delivered, left, right):
                        want = False
                        decision["reason"] = (decision["reason"] + "; split rejected because the two parts do not match the cue").strip("; ")
                if want and _stray_fragment(pause):
                    want = False
                    decision["reason"] = (decision["reason"] + "; split rejected because one side of the pause is a stray fragment, not a turn of its own").strip("; ")
                if want:
                    check_left, check_right = _source_parts(piece, pause, answer)
                    if _only_honorific(check_left) or _only_honorific(check_right):
                        want = False
                        decision["reason"] = (decision["reason"] + "; split rejected because one source part would be only an honorific").strip("; ")
                    elif translation_made and (_only_honorific(left) or _only_honorific(right)):
                        want = False
                        decision["reason"] = (decision["reason"] + "; split rejected because one part would be only an honorific").strip("; ")
                if want and not translation_made:
                    left_src = _join(pause["left_words"])
                    right_src = _join(pause["right_words"])
                    left, right = left_src, right_src
                if want:
                    a = dict(piece)
                    b = dict(piece)
                    a["end"] = round(pause["left_end"], 3)
                    b["start"] = round(max(pause["right_start"], a["end"]), 3)
                    source_left, source_right = _source_parts(piece, pause, answer)
                    if translation_made:
                        a["text"] = left
                        b["text"] = right
                        a["translated_text"] = left
                        b["translated_text"] = right
                    else:
                        a["text"] = source_left
                        b["text"] = source_right
                    a["corrected_text"] = source_left
                    b["corrected_text"] = source_right
                    if not translation_made:
                        a["original_text"] = piece.get("original_text") or source_left
                        b["original_text"] = piece.get("original_text") or source_right
                    else:
                        a["original_text"] = source_left
                        b["original_text"] = source_right
                    if clean_marks:
                        from .subtitle_monitor import clean_punctuation
                        for part in (a, b):
                            cleaned, _, _, _ = clean_punctuation(part.get("text") or "")
                            part["text"] = cleaned
                            if translation_made:
                                part["translated_text"] = cleaned
                    nxt.extend([a, b])
                    decision["split"] = True
                    splits += 1
                    changed = True
                else:
                    nxt.append(piece)
                decisions.append(decision)
            pieces = nxt
            if not changed:
                break
        out.extend(pieces)
    for i, c in enumerate(out, start=1):
        c["id"] = i
    log = {
        "check": "pause_sentence_split",
        "signal": {"cues_with_long_pause": len(candidates), "candidates": candidates},
        "target": "split a cue when the AI judges that a long pause separates two turns, such as an address and the remark after it, or a change of speaker",
        "control_action": (
            f"split {splits} cue(s) at a long pause after the AI judged the parts to be separate sentences or speakers"
            if splits
            else "no cue was split at a pause"
        ),
        "decisions": decisions,
        "after": 0,
    }
    return out, log
