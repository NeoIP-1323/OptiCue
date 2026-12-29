"""Spelling and sound similarity used to propose likely name mistakes."""
from __future__ import annotations

import re
import unicodedata

_VOWELS = set("aeiouy")


def normalize(word: str) -> str:
    word = unicodedata.normalize("NFKC", word).casefold()
    return re.sub(r"[^\w]", "", word)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def spelling_similarity(a: str, b: str) -> float:
    a, b = normalize(a), normalize(b)
    if not a and not b:
        return 1.0
    return 1.0 - levenshtein(a, b) / max(len(a), len(b), 1)


def metaphone(word: str) -> str:
    """A compact Metaphone-style key, enough to compare names that sound alike."""
    w = re.sub(r"[^a-z]", "", normalize(word))
    if not w:
        return ""
    # initial special cases
    for pre, rep in (("kn", "n"), ("gn", "n"), ("pn", "n"), ("wr", "r"), ("ae", "e"), ("wh", "w"), ("x", "s")):
        if w.startswith(pre):
            w = rep + w[len(pre):]
            break
    out = []
    i = 0
    n = len(w)
    while i < n:
        c = w[i]
        nxt = w[i + 1] if i + 1 < n else ""
        prev = w[i - 1] if i > 0 else ""
        if c == prev and c != "c":
            i += 1
            continue
        if c in _VOWELS:
            if i == 0:
                out.append(c.upper())
        elif c == "b":
            if not (i == n - 1 and prev == "m"):
                out.append("B")
        elif c == "c":
            if nxt == "h" or (nxt == "i" and i + 2 < n and w[i + 2] == "a"):
                out.append("X")
            elif nxt in "iey":
                out.append("S")
            else:
                out.append("K")
        elif c == "d":
            if nxt == "g" and i + 2 < n and w[i + 2] in "iey":
                out.append("J")
            else:
                out.append("T")
        elif c == "g":
            if nxt == "h":
                if i + 2 < n and w[i + 2] in _VOWELS:
                    out.append("K")
            elif nxt == "n" and i + 2 >= n:
                pass
            elif nxt in "iey":
                out.append("J")
            else:
                out.append("K")
        elif c == "h":
            if prev not in _VOWELS and nxt in _VOWELS:
                out.append("H")
            elif prev in _VOWELS and nxt not in _VOWELS:
                pass
            elif prev not in "csp tg".replace(" ", ""):
                out.append("H")
        elif c in "jk":
            if c == "k" and prev == "c":
                pass
            else:
                out.append("J" if c == "j" else "K")
        elif c == "p":
            out.append("F" if nxt == "h" else "P")
        elif c == "q":
            out.append("K")
        elif c == "s":
            if nxt == "h" or (nxt == "i" and i + 2 < n and w[i + 2] in "oa"):
                out.append("X")
            else:
                out.append("S")
        elif c == "t":
            if nxt == "h":
                out.append("0")
            elif nxt == "i" and i + 2 < n and w[i + 2] in "oa":
                out.append("X")
            else:
                out.append("T")
        elif c == "v":
            out.append("F")
        elif c == "w" or c == "y":
            if nxt in _VOWELS:
                out.append(c.upper())
        elif c == "x":
            out.append("KS")
        elif c == "z":
            out.append("S")
        else:
            out.append(c.upper())
        i += 1
    return "".join(out)


def sound_similarity(a: str, b: str) -> float:
    ka, kb = metaphone(a), metaphone(b)
    if not ka or not kb:
        return 0.0
    return 1.0 - levenshtein(ka, kb) / max(len(ka), len(kb))


def similarity(a: str, b: str) -> float:
    return max(spelling_similarity(a, b), sound_similarity(a, b))


def closeness(a: str, b: str) -> float:
    """Close in sound or spelling, without treating a tiny shared sound key as a match.

    Metaphone drops vowels, so short keys such as MK can make unrelated names look identical.
    When the keys are that short and the spellings are far apart, use spelling only.
    """
    spell = spelling_similarity(a, b)
    sound = sound_similarity(a, b)
    if min(len(metaphone(a)), len(metaphone(b))) <= 2 and spell < 0.55:
        return spell
    return max(spell, sound)
