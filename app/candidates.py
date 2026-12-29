"""Code proposes likely name mistakes by spelling and sound. The model decides."""
from __future__ import annotations

import re
from typing import Any

from .phonetic import closeness, normalize, spelling_similarity
from .support import support_forms
from .japanese import (
    PROPOSE_THRESHOLD,
    best_support_match,
    find_japanese_name_spans,
    japanese_support_forms,
)

TOKEN = re.compile(r"[\w'’-]+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return TOKEN.findall(text.replace("\n", " "))


def find_candidates(cues: list[dict[str, Any]], document: dict[str, Any] | None, threshold: float = 0.72, japanese_readings: bool = True) -> dict[int, list[dict[str, Any]]]:
    forms = support_forms(document)
    result: dict[int, list[dict[str, Any]]] = {}
    if not forms:
        return result
    exact = {normalize(f["form"]) for f in forms}
    for cue in cues:
        text = cue.get("text", "")
        toks = _tokens(text)
        found: list[dict[str, Any]] = []
        for f in forms:
            n = max(1, len(f["form"].split()))
            for size in {n}:
                for i in range(0, len(toks) - size + 1):
                    span = " ".join(toks[i:i + size])
                    nspan = normalize(span)
                    if not nspan or nspan in exact:
                        continue
                    # A span that already contains the correct spelling is not a mistake.
                    if any(normalize(t) in exact for t in toks[i:i + size]):
                        continue
                    if len(nspan) < 3:
                        continue
                    score = closeness(span, f["form"])
                    spell = spelling_similarity(span, f["form"])
                    if score >= threshold or spell >= 0.65:
                        found.append({
                            "text": span,
                            "suggested": f["form"],
                            "support_entry": f["entry"],
                            "score": round(max(score, spell), 3),
                        })
        # keep the best suggestion per span
        best: dict[str, dict[str, Any]] = {}
        for c in found:
            key = c["text"].casefold()
            if key not in best or c["score"] > best[key]["score"]:
                best[key] = c
        if japanese_readings:
            for cand in _japanese_candidates(text, document):
                key = cand["text"].casefold()
                if key not in best or cand["score"] > best[key]["score"]:
                    best[key] = cand
        if best:
            result[cue["id"]] = sorted(best.values(), key=lambda c: -c["score"])
    return result


def _japanese_candidates(text: str, document: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Likely Japanese name mistakes, compared by reading rather than by characters."""
    jp_forms = japanese_support_forms(document)
    if not jp_forms:
        return []
    found = []
    for span in find_japanese_name_spans(text):
        match = best_support_match(span["text"], jp_forms, threshold=PROPOSE_THRESHOLD)
        if not match:
            continue
        # An unmarked katakana run is only a candidate when the reading is the same.
        if not span["marked"] and match["score"] < 0.999:
            continue
        found.append({
            "text": span["text"],
            "suggested": match["form"],
            "support_entry": match["entry"],
            "score": match["score"],
            "matched_by": "reading",
        })
    return found
