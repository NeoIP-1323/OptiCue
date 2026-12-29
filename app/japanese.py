"""Japanese name comparison by reading.

pykakasi reads kana reliably, but it often gives kanji names the wrong reading
(尾室 -> おしつ, 津上 -> つうえ). Support-document names therefore take their reading
from the romanised name stored in the same entry, e.g. Takahiro Omuro (尾室 隆弘).
Subtitle text is converted to romaji with pykakasi, which is reliable for kana and
for the common kanji that speech recognition tends to write.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from .phonetic import levenshtein
from .support import LISTS, split_entry

try:
    import pykakasi
    _KKS = pykakasi.kakasi()
except Exception:  # pragma: no cover - dependency missing
    _KKS = None

JP_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\u3005\u30fc]")
KANA_CHAR = re.compile(r"[\u3040-\u30ff\u30fc]")
LATIN = re.compile(r"[A-Za-z]")

HONORIFICS = ("さん", "ちゃん", "くん", "君", "様", "さま", "殿")
SUFFIXES = tuple(sorted(HONORIFICS, key=len, reverse=True))
PARTICLES = set("のはがをにへとでもや")

# Close enough to treat as the same name when the match is unambiguous.
NEAR_THRESHOLD = 0.80
# Proposed to the model as a likely mistake, but not applied by code on its own.
PROPOSE_THRESHOLD = 0.72
AMBIGUITY_GAP = 0.08


def has_japanese(text: str) -> bool:
    return bool(JP_CHAR.search(text or ""))


def _strip_marks(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def normalize_reading(text: str) -> str:
    """Romaji folded so long vowels and macrons do not separate the same name."""
    s = _strip_marks(unicodedata.normalize("NFKC", text or "")).lower()
    s = re.sub(r"[^a-z]", "", s)
    s = s.replace("ou", "o").replace("oo", "o")
    s = s.replace("uu", "u").replace("aa", "a")
    s = s.replace("ei", "e").replace("ee", "e")
    s = re.sub(r"([aeiou])\1+", r"\1", s)
    return s


def subtitle_reading(text: str) -> str:
    if not text or _KKS is None:
        return ""
    romaji = "".join(item.get("hepburn", "") for item in _KKS.convert(unicodedata.normalize("NFKC", text)))
    return normalize_reading(romaji)


def reading_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 1.0 - levenshtein(a, b) / max(len(a), len(b))


def _is_latin(text: str) -> bool:
    return bool(LATIN.search(text or "")) and not has_japanese(text)


def _is_japanese(text: str) -> bool:
    return has_japanese(text)


def japanese_support_forms(document: dict[str, Any] | None) -> list[dict[str, str]]:
    """Japanese spellings from the support document, each with a comparable reading."""
    forms: list[dict[str, str]] = []
    if not document or document.get("status") != "saved":
        return forms
    seen: set[str] = set()

    def add(form: str, reading: str, entry: str) -> None:
        form = (form or "").strip()
        reading = normalize_reading(reading)
        if not form or not reading or not _is_japanese(form):
            return
        key = form
        if key in seen:
            return
        seen.add(key)
        forms.append({"form": form, "reading": reading, "entry": entry})

    for kind in LISTS:
        for entry in document.get(kind) or []:
            entry = str(entry)
            base, alias = split_entry(entry)
            sides = [base] + ([alias] if alias else [])
            latin = [s for s in sides if _is_latin(s)]
            japanese = [s for s in sides if _is_japanese(s)]
            if not japanese:
                continue
            jp = japanese[0]
            jp_parts = jp.split()
            roman_parts = latin[0].split() if latin else []
            # A kana form already shows its pronunciation. The Latin side of a term is often an
            # English label, not a romanisation, so the reading comes from the kana form itself.
            if all(KANA_CHAR.match(ch) or ch.isspace() or ch in "\u30fb\u3000" for ch in jp):
                for part in jp_parts:
                    add(part, subtitle_reading(part), entry)
                if len(jp_parts) > 1:
                    add("".join(jp_parts), subtitle_reading("".join(jp_parts)), entry)
                continue
            paired: list[tuple[str, str]] = []
            if roman_parts and len(roman_parts) == len(jp_parts):
                # English order is given name then family name; Japanese order is the reverse.
                aligned = list(reversed(roman_parts)) if len(roman_parts) == 2 else roman_parts
                paired = list(zip(jp_parts, aligned))
            elif roman_parts and len(jp_parts) == 1 and len(roman_parts) == 1:
                paired = [(jp_parts[0], roman_parts[0])]
            if paired:
                for part, roman in paired:
                    add(part, roman, entry)
                if len(paired) > 1:
                    add("".join(p for p, _ in paired), "".join(r for _, r in paired), entry)
                    add(" ".join(p for p, _ in paired), " ".join(r for _, r in paired), entry)
            else:
                for part in jp_parts:
                    add(part, subtitle_reading(part), entry)
                if len(jp_parts) > 1:
                    add("".join(jp_parts), subtitle_reading("".join(jp_parts)), entry)
    return forms


def _name_core_before(text: str, suffix_at: int) -> tuple[int, int] | None:
    """Japanese characters immediately before a suffix, without a leading particle phrase."""
    i = suffix_at
    while i > 0 and JP_CHAR.match(text[i - 1]):
        i -= 1
    start = i
    chunk = text[start:suffix_at]
    if not chunk:
        return None
    # Drop everything up to and including the last particle, e.g. ユニットの尾崎 -> 尾崎.
    cut = -1
    for idx, ch in enumerate(chunk):
        if ch in PARTICLES and idx < len(chunk) - 1:
            cut = idx
    if cut >= 0:
        start = start + cut + 1
        chunk = text[start:suffix_at]
    if len(chunk) < 2 or len(chunk) > 8:
        return None
    return start, suffix_at


def find_japanese_name_spans(text: str) -> list[dict[str, Any]]:
    """Name-like spans: text before an honorific, plus standalone katakana runs."""
    spans: list[dict[str, Any]] = []
    if not text or not has_japanese(text):
        return spans
    occupied: list[tuple[int, int]] = []

    def overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e in occupied)

    for suffix in SUFFIXES:
        start_search = 0
        while True:
            at = text.find(suffix, start_search)
            if at < 0:
                break
            start_search = at + 1
            core = _name_core_before(text, at)
            if not core:
                continue
            s, e = core
            if overlaps(s, e):
                continue
            occupied.append((s, e))
            spans.append({
                "start": s,
                "end": e,
                "text": text[s:e],
                "suffix": suffix,
                "marked": True,
            })

    for m in re.finditer(r"[\u30a0-\u30ff\u30fc]{3,8}", text):
        s, e = m.start(), m.end()
        if overlaps(s, e):
            continue
        occupied.append((s, e))
        spans.append({"start": s, "end": e, "text": m.group(0), "suffix": "", "marked": False})
    spans.sort(key=lambda x: x["start"])
    return spans


def rank_support(span: str, forms: list[dict[str, str]]) -> list[tuple[float, dict[str, str]]]:
    reading = subtitle_reading(span)
    ranked = []
    for f in forms:
        if f["form"] == span:
            continue
        ranked.append((reading_similarity(reading, f["reading"]), f))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def best_support_match(span: str, forms: list[dict[str, str]], threshold: float = NEAR_THRESHOLD) -> dict[str, Any] | None:
    """One clearly closest support spelling, or None if not close or ambiguous."""
    if not span or not forms:
        return None
    if any(f["form"] == span for f in forms):
        return None
    # A span that already contains the correct spelling is not a mistake.
    if any(len(f["form"]) >= 2 and f["form"] in span and f["form"] != span for f in forms):
        return None
    ranked = rank_support(span, forms)
    if not ranked or ranked[0][0] < threshold:
        return None
    if len(ranked) > 1 and ranked[1][0] >= threshold and ranked[0][0] - ranked[1][0] < AMBIGUITY_GAP:
        return None
    # Same reading tied to two different spellings is ambiguous.
    if len(ranked) > 1 and ranked[1][1]["form"] != ranked[0][1]["form"] and abs(ranked[0][0] - ranked[1][0]) < 0.001 and ranked[0][0] >= threshold:
        return None
    score, form = ranked[0]
    return {"form": form["form"], "entry": form["entry"], "score": round(score, 3), "reading": form["reading"]}


def contained_support_form(text: str, forms: list[dict[str, str]]) -> dict[str, str] | None:
    """Longest Japanese support form that equals or is contained in the replacement."""
    hits = [f for f in forms if len(f["form"]) >= 2 and f["form"] in (text or "")]
    if not hits:
        return None
    hits.sort(key=lambda f: len(f["form"]), reverse=True)
    return hits[0]


def strip_name_affixes(text: str) -> str:
    text = (text or "").strip()
    text = text.strip(".,!?;:\"'“”‘’()[]{}…-—、。！？「」『』")
    changed = True
    while changed and text:
        changed = False
        for suffix in SUFFIXES:
            if text.endswith(suffix) and len(text) > len(suffix):
                text = text[: -len(suffix)]
                changed = True
                break
    return text
