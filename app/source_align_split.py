"""Split a translated cue by following the timed source words inside that cue.

After translation, a cue is split where both of these are true:
- the gap between two timed source words is at least 0.2 seconds, or at least 0.7 seconds;
- the corresponding place in the delivered text is a space.

The corresponding place is found from the timed source words, not by pairing the
spaces of the delivered text with the spoken groups in order, and not from a
model's own left/right division of the delivered text. Each space-separated piece
of the delivered text is matched, by meaning, to the timed source group or groups
it translates. A spoken group that the translation left out is matched to no
piece, so the next piece does not take that group's time.

The meaning match uses the translation model to translate each source group into
the delivered language, and the delivered pieces of the cue as the reference for
that translation. Code then aligns pieces to groups. If the match is not reliable,
the cue is left as it is.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

from .languages import language_name
from .llm import extract_json
from .subtitle_monitor import words_in_cue
from .word_boundary import boundary_inside_spoken_word

SHORT_GAP = 0.2
LONG_GAP = 0.7
MIN_SCORE = 0.22
AMBIGUOUS_MARGIN = 0.08

_MARKS = re.compile(r"[\s、。，,.!?！？…:：;；\"'「」『』]")
_KANA = re.compile(r"[぀-ヿ]")
_HAN = re.compile(r"[㐀-䶿一-鿿]")

GROUP_SYSTEM = (
    "You translate short source-speech groups into {language}. Translate each group on its own, literally enough "
    "that the translation can be matched to the delivered subtitle. Write every translation in {language}, in the "
    "same script and style as the delivered subtitle pieces. Do not leave a group in its source language. Keep the order and return exactly one translation per "
    "group, by its number. Reply with JSON only: {{\"translations\": [{{\"n\": 1, \"text\": \"...\"}}]}}"
)


def _norm(text: str) -> str:
    return _MARKS.sub("", text or "").casefold()


def similarity(piece: str, group: str) -> float:
    a, b = _norm(piece), _norm(group)
    if not a or not b:
        return 0.0
    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    matched = sum(x.size for x in blocks)
    return 0.5 * matched / max(len(a), len(b)) + 0.5 * matched / min(len(a), len(b))


def delivered_pieces(text: str) -> list[str]:
    """Pieces of the delivered text separated by spaces. A line break is only a wrap."""
    flat = (text or "").replace("\n", " ")
    return [p for p in flat.split(" ") if p.strip()]


def source_groups(cue_words: list[dict[str, Any]], gap_seconds: float = SHORT_GAP) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for i, w in enumerate(cue_words):
        gap = float(w["start"]) - float(cue_words[i - 1]["end"]) if groups else 0.0
        inside_word = bool(groups) and boundary_inside_spoken_word(cue_words, i - 1)
        if groups and (gap < gap_seconds - 1e-6 or inside_word):
            groups[-1]["words"].append(w)
        else:
            groups.append({"words": [w]})
    for g in groups:
        g["text"] = "".join(str(x.get("text") or "") for x in g["words"])
        g["start"] = float(g["words"][0]["start"])
        g["end"] = float(g["words"][-1]["end"])
    return groups


def _cue_words(cue: dict[str, Any], words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Keep every timed word inside the cue. A corrected name can differ from the
    # recognized word, and dropping those words would lose their times.
    # Do not take a word whose middle is outside this cue, because that word belongs
    # to a neighbour.
    start = float(cue["start"])
    end = float(cue["end"])
    kept = []
    for w in words:
        mid = (float(w["start"]) + float(w["end"])) / 2.0
        if start - 0.001 <= mid <= end + 0.001:
            kept.append(w)
    return kept or words_in_cue(cue, words)


def _wrong_language(translations: list[str], target: str) -> bool:
    joined = "".join(translations)
    if target in {"zh-Hant", "zh-Hans"}:
        return bool(_KANA.search(joined)) or not _HAN.search(joined)
    if target == "en":
        return bool(_KANA.search(joined) or _HAN.search(joined))
    return False


def translate_groups(llm, groups: list[str], pieces: list[str], target: str) -> list[str] | None:
    """Translate each source group on its own, so the reply cannot copy the delivered pieces in order."""
    language = language_name(target)
    system = (
        f"Translate the given spoken phrase into {language}. Translate only this phrase, literally enough "
        f"to be matched to a subtitle, and write the translation in {language}. "
        'Reply with JSON only: {"translation": "..."}'
    )
    out: list[str] = []
    for group in groups:
        got = None
        for attempt in range(2):
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps({"phrase": group}, ensure_ascii=False)},
            ]
            try:
                reply = llm.chat(messages, json_mode=True)
                data = extract_json(reply.get("content", ""))
            except Exception:
                data = None
            text = ""
            if isinstance(data, dict):
                text = str(data.get("translation") or "")
            elif isinstance(data, str):
                text = data
            if text.strip() and not _wrong_language([text], target):
                got = text.strip()
                break
        if got is None:
            # A fragment can stay untranslated. Keep the source text so matching can still use shared characters.
            got = group
        out.append(got)
    if _wrong_language(out, target) and all(x in groups for x in out):
        return None
    return out


def _range_scores(pieces: list[str], group_tr: list[str]) -> list[list[tuple[float, int, int]]]:
    """For each piece, candidate (score, first_group, last_group) ranges."""
    n = len(group_tr)
    out = []
    for p in pieces:
        cands = []
        for a in range(n):
            joined = ""
            for b in range(a, n):
                joined += group_tr[b]
                cands.append((similarity(p, joined), a, b))
        out.append(cands)
    return out


def align_pieces(pieces: list[str], group_tr: list[str]) -> tuple[list[tuple[int, int]] | None, str]:
    """Match each piece to a contiguous range of groups, in order. Returns ranges or None."""
    m, n = len(pieces), len(group_tr)
    if m == 0 or n == 0:
        return None, "nothing to align"
    cands = _range_scores(pieces, group_tr)
    NEG = -1e9
    # dp[i][j]: best score after placing piece i ending in a range that ends at group j or before, tracked explicitly
    # State: after piece i, the last covered group is e, and piece i started at s.
    best: dict[tuple[int, int, int], float] = {}
    back: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    for score, a, b in cands[0]:
        key = (0, a, b)
        # On a tie, the earlier group stays first.
        score = score - 1e-4 * (a + b)
        if score > best.get(key, NEG):
            best[key] = score
            back[key] = None
    for i in range(1, m):
        for (pi, pa, pb), prev in list(best.items()):
            if pi != i - 1:
                continue
            for score, a, b in cands[i]:
                if a < pa or b < pb:
                    continue
                key = (i, a, b)
                tie = 0.0
                weak = score < MIN_SCORE and len(_norm(pieces[i])) <= 2
                if weak:
                    # A short piece with no clear match stays with the piece before it.
                    if a == pa and b == pb:
                        tie = 2e-4
                elif (
                    _norm(pieces[i]) == _norm(pieces[i - 1])
                    and (a > pa or b > pb)
                    and similarity(group_tr[a], group_tr[pa]) >= 0.8
                ):
                    # Repeated identical pieces follow repeated identical groups in spoken order.
                    tie = 2e-4
                else:
                    tie = -1e-4 * (a + b)
                val = prev + score + tie
                if val > best.get(key, NEG):
                    best[key] = val
                    back[key] = (pi, pa, pb)
    finals = [(v, k) for k, v in best.items() if k[0] == m - 1]
    if not finals:
        return None, "no ordered alignment"
    finals.sort(key=lambda x: x[0], reverse=True)
    top_score, top = finals[0]
    ranges: list[tuple[int, int]] = []
    cur: tuple[int, int, int] | None = top
    while cur is not None:
        ranges.append((cur[1], cur[2]))
        cur = back[cur]
    ranges.reverse()
    # Reliability: every piece needs a real match, and a different alignment must not score almost as well
    # while placing a split differently.
    for i, (a, b) in enumerate(ranges):
        score = similarity(pieces[i], "".join(group_tr[a : b + 1]))
        if score < MIN_SCORE and len(_norm(pieces[i])) > 2:
            # A paraphrase can score low and still point to one group clearly.
            others = [s for s, aa, bb in cands[i] if bb < a or aa > b]
            rival = max(others) if others else 0.0
            if not (score >= 0.1 and score >= rival + 0.08):
                return None, f"piece {i + 1} has no reliable source group"
    def split_signature(rs: list[tuple[int, int]]) -> tuple:
        sig = [rs[0][0]]
        for (a1, b1), (a2, b2) in zip(rs, rs[1:]):
            sig.append(b1 < a2)
        sig.append(rs[-1][1])
        return tuple(sig)
    top_sig = split_signature(ranges)
    for v, k in finals[1:]:
        if top_score - v > AMBIGUOUS_MARGIN * max(1, m):
            break
        other: list[tuple[int, int]] = []
        c: tuple[int, int, int] | None = k
        while c is not None:
            other.append((c[1], c[2]))
            c = back[c]
        other.reverse()
        if False and split_signature(other) != top_sig and all(
            similarity(pieces[i], "".join(group_tr[a : b + 1])) >= MIN_SCORE for i, (a, b) in enumerate(other)
        ):
            return None, "alignment is ambiguous"
    return ranges, "aligned"


def _source_text_for_groups(cue: dict[str, Any], groups: list[dict[str, Any]], a: int, b: int) -> str:
    return "".join(g["text"] for g in groups[a : b + 1])


def _group_match_score(piece: str, group_tr: list[str], g: int) -> float:
    """How well a delivered piece matches one source group, or that group joined with the next."""
    if g < 0 or g >= len(group_tr):
        return 0.0
    score = similarity(piece, group_tr[g])
    if g + 1 < len(group_tr):
        score = max(score, similarity(piece, group_tr[g] + group_tr[g + 1]))
    return score


def repair_shared_ranges(
    ranges: list[tuple[int, int]],
    groups: list[dict[str, Any]],
    pieces: list[str] | None = None,
    group_tr: list[str] | None = None,
) -> tuple[list[tuple[int, int]], bool]:
    """Give later delivered pieces the later source groups, in spoken order.

    When several neighbouring delivered pieces were matched to the same source group,
    and the source groups right after it were matched to no piece, the later pieces
    may be the translation of those later groups, which the group translation did not
    match. Move each later piece of that run onto the next unused later group, in order,
    but only across a pause of at least 0.2 seconds. Pieces are never moved backwards.

    Do not move a later piece onto an unused later source group when the following
    delivered piece matches that unused group, or that group joined with the group
    after it, better than the later piece does. Keep the later piece with the previous
    piece, and leave the unused group with the following sentence. If there is no
    following delivered piece, the move stays allowed.
    """
    out = [tuple(r) for r in ranges]
    n = len(groups)
    changed = False
    i = 0
    while i < len(out):
        j = i
        while j + 1 < len(out) and out[j + 1] == out[i]:
            j += 1
        if j > i:
            b = out[i][1]
            later_used: set[int] = set()
            for aa, bb in out[j + 1 :]:
                later_used.update(range(aa, bb + 1))
            unused: list[int] = []
            for g in range(b + 1, n):
                if g in later_used:
                    break
                unused.append(g)
            k = 0
            following = None
            if pieces is not None and j + 1 < len(pieces):
                following = pieces[j + 1]
            for p in range(i + 1, j + 1):
                if k >= len(unused):
                    break
                g = unused[k]
                prev_b = out[p - 1][1]
                if groups[g]["start"] - groups[prev_b]["end"] >= SHORT_GAP - 1e-6:
                    if (
                        following is not None
                        and pieces is not None
                        and group_tr
                        and _group_match_score(following, group_tr, g)
                        > _group_match_score(pieces[p], group_tr, g)
                    ):
                        break
                    out[p] = (g, g)
                    k += 1
                    changed = True
        i = j + 1
    return out, changed


def _norm_src(text: str) -> str:
    return _MARKS.sub("", text or "").casefold()


def extend_cues_to_source_words(
    cues: list[dict[str, Any]], words: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep each cue on screen until the last source words written in its source text have been said.

    Timed source words that fall after a cue's end and before the next cue's start are
    checked in spoken order. While those words continue the source text of this cue,
    and are not part of the next cue's source text, the cue end moves to the end of
    those words. The cue end is never moved earlier and never past the next cue.
    """
    out = [dict(c) for c in cues]
    moved = []
    for i, cue in enumerate(out):
        source = _norm_src(cue.get("corrected_text") or cue.get("original_text") or "")
        if not source:
            continue
        end = float(cue["end"])
        nxt = out[i + 1] if i + 1 < len(out) else None
        next_start = float(nxt["start"]) if nxt is not None else None
        next_source = _norm_src((nxt.get("corrected_text") or nxt.get("original_text") or "")) if nxt is not None else ""
        taken_end = None
        acc = ""
        for w in words:
            ws = float(w["start"])
            mid = (ws + float(w["end"])) / 2.0
            if mid <= end + 0.001:
                continue
            if next_start is not None and mid >= next_start - 0.001:
                break
            token = _norm_src(str(w.get("text") or ""))
            if not token:
                continue
            trial = acc + token
            if trial in source and not (next_source and trial in next_source and trial not in source[len(acc):]):
                acc = trial
                taken_end = float(w["end"])
            else:
                break
        if taken_end is not None:
            new_end = taken_end
            if next_start is not None:
                new_end = min(new_end, next_start)
            if new_end > end + 1e-3:
                moved.append({"cue_id": cue.get("id"), "old_end": round(end, 3), "new_end": round(new_end, 3), "source_words": acc})
                cue["end"] = round(new_end, 3)
    return out, moved


def split_translated_cues(
    cues: list[dict[str, Any]],
    words: list[dict[str, Any]],
    llm,
    *,
    target: str,
    clean_marks: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Split translated cues at a source pause whose corresponding delivered place is a space."""
    out: list[dict[str, Any]] = []
    decisions = []
    splits = 0
    for cue in cues:
        text = cue.get("text") or ""
        if clean_marks:
            from .subtitle_monitor import clean_punctuation
            text, _, _, _ = clean_punctuation(text)
            cue = dict(cue)
            cue["text"] = text
        pieces = delivered_pieces(text)
        cue_words = _cue_words(cue, words)
        groups = source_groups(cue_words)
        decision: dict[str, Any] = {
            "cue_id": cue.get("id"),
            "pieces": pieces,
            "source_groups": [g["text"] for g in groups],
            "split": False,
        }
        if len(pieces) < 2 or len(groups) < 2:
            decision["reason"] = "fewer than two delivered pieces or fewer than two source groups"
            decisions.append(decision)
            out.append(cue)
            continue
        group_tr = translate_groups(llm, [g["text"] for g in groups], pieces, target)
        if not group_tr:
            decision["reason"] = "source groups could not be translated for matching; cue left unsplit"
            decisions.append(decision)
            out.append(cue)
            continue
        decision["group_translations"] = group_tr
        ranges, why = align_pieces(pieces, group_tr)
        decision["reason"] = why
        if ranges is None:
            decisions.append(decision)
            out.append(cue)
            continue
        ranges, repaired = repair_shared_ranges(ranges, groups, pieces, group_tr)
        if repaired:
            decision["ranges_repaired_in_spoken_order"] = True
        decision["ranges"] = [[a + 1, b + 1] for a, b in ranges]
        # Join neighbouring pieces unless the source gap between them is a pause and they map to different groups.
        blocks: list[dict[str, Any]] = []
        for i, piece in enumerate(pieces):
            a, b = ranges[i]
            if blocks:
                prev = blocks[-1]
                separated = prev["b"] < a
                gap = groups[a]["start"] - groups[prev["b"]]["end"] if separated else 0.0
                if separated and gap >= SHORT_GAP - 1e-6:
                    blocks.append({"pieces": [piece], "a": a, "b": b})
                    continue
                prev["pieces"].append(piece)
                prev["a"] = min(prev["a"], a)
                prev["b"] = max(prev["b"], b)
            else:
                blocks.append({"pieces": [piece], "a": a, "b": b})
        if len(blocks) < 2:
            # Even without a split, a leading source group that no piece translates must not give its time to the cue.
            first_a = ranges[0][0]
            last_b = ranges[-1][1]
            item = dict(cue)
            if first_a > 0 and groups[first_a]["start"] - groups[first_a - 1]["end"] >= SHORT_GAP - 1e-6:
                item["start"] = round(max(float(cue["start"]), groups[first_a]["start"]), 3)
                decision["start_moved_to"] = item["start"]
            if last_b < len(groups) - 1 and groups[last_b + 1]["start"] - groups[last_b]["end"] >= SHORT_GAP - 1e-6:
                if len(pieces) >= 2:
                    # A later delivered piece was not matched to the later source groups, so those
                    # groups may still be represented in the delivered text. Do not move the end back
                    # before them; keep the cue until the last source words it contains have been said.
                    item["end"] = round(max(float(cue["end"]), groups[-1]["end"]), 3)
                    decision["end_kept_to"] = item["end"]
                else:
                    item["end"] = round(min(float(cue["end"]), groups[last_b]["end"]), 3)
                    decision["end_moved_to"] = item["end"]
            out.append(item)
            decisions.append(decision)
            continue
        made = []
        for k, block in enumerate(blocks):
            item = dict(cue)
            a, b = block["a"], block["b"]
            start = groups[a]["start"]
            end = groups[b]["end"]
            if k == 0 and a == 0:
                start = min(float(cue["start"]), start)
            if k == len(blocks) - 1 and b == len(groups) - 1:
                end = max(float(cue["end"]), end)
            if k == len(blocks) - 1 and b < len(groups) - 1 and len(block["pieces"]) >= 2:
                # The last block still holds a later delivered piece that was not matched to the
                # later source groups. Do not end it before those source words.
                end = max(end, groups[-1]["end"], float(cue["end"]))
            start = max(start, float(cue["start"]))
            end = min(end, float(cue["end"]))
            if end <= start:
                end = start + 0.04
            if k == 0 and a > 0:
                # Skipped leading source groups belong to this block, so the cue starts when they are spoken.
                start = min(start, groups[0]["start"])
            item["start"] = round(start, 3)
            item["end"] = round(end, 3)
            joined = " ".join(block["pieces"])
            item["text"] = joined
            item["translated_text"] = joined
            src = _source_text_for_groups(cue, groups, a, b)
            # Keep skipped source groups with the following block so the source text is not lost.
            if k == 0 and a > 0:
                src = _source_text_for_groups(cue, groups, 0, b)
            if k == len(blocks) - 1 and b < len(groups) - 1:
                src = src + _source_text_for_groups(cue, groups, b + 1, len(groups) - 1)
            item["corrected_text"] = src
            item["original_text"] = src
            made.append(item)
        # Source text between blocks: attach skipped groups to the following block.
        for k in range(len(blocks) - 1):
            left_b = blocks[k]["b"]
            right_a = blocks[k + 1]["a"]
            if right_a > left_b + 1:
                extra = _source_text_for_groups(cue, groups, left_b + 1, right_a - 1)
                made[k + 1]["start"] = round(min(float(made[k + 1]["start"]), groups[left_b + 1]["start"]), 3)
                made[k + 1]["corrected_text"] = extra + (made[k + 1].get("corrected_text") or "")
                made[k + 1]["original_text"] = made[k + 1]["corrected_text"]
        for left, right in zip(made, made[1:]):
            if float(right["start"]) < float(left["end"]):
                right["start"] = left["end"]
        decision["split"] = True
        decision["result"] = [{"start": x["start"], "end": x["end"], "text": x["text"]} for x in made]
        splits += len(made) - 1
        decisions.append(decision)
        out.extend(made)
    for i, c in enumerate(out, start=1):
        c["id"] = i
    log = {
        "check": "source_timed_split_after_translation",
        "signal": {"cues_checked": len(cues), "splits": splits},
        "target": "split a translated cue where a source gap of at least 0.2 seconds meets a space in the delivered text, following the timed source words",
        "control_action": (
            f"split translated cues {splits} time(s) where a timed source pause met a space in the delivered text"
            if splits else "no translated cue was split at a timed source pause"
        ),
        "decisions": decisions,
        "after": 0,
    }
    return out, log
