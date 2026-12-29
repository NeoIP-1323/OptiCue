"""Facts the research step keeps from fetched sources: gender, lore terms, and target-language forms.

Everything here is read from Wikipedia or Wikidata. Nothing is guessed from a name, and no
translated form is stored unless a target-language source writes it.
"""
from __future__ import annotations

import re
from typing import Any, Callable

JP = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
KANA = re.compile(r"[\u3040-\u30ff]")
HAN = re.compile(r"[\u3400-\u9fff]")
# Wiki markup closes a heading with equals signs. The HTML-to-text reader
# emits only the opening marks. Never consume the next line as a heading.
HEADING = re.compile(r"^(={2,6})(?!=)[ \t]*([^\r\n]+?)(?:[ \t]*\1)?[ \t]*\r?$", re.M)

# Wikidata P21 sex or gender values.
P21_GENDER = {
    "Q6581097": "male",
    "Q6581072": "female",
    "Q1052281": "transgender female",
    "Q2449503": "transgender male",
    "Q48270": "non-binary",
    "Q1097630": "intersex",
}

_EN_FEMALE = re.compile(r"\b(?:she|her|hers|herself)\b", re.I)
_EN_MALE = re.compile(r"\b(?:he|him|his|himself)\b", re.I)
_ACTOR = re.compile(r"\b(?:portrayed|played|voiced|acted|dubbed)\b", re.I)


def split_base(entry: str) -> str:
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", entry.strip())
    return (m.group(1) if m else entry).strip()


def entry_forms(entry: str) -> list[str]:
    """Base name and alias of 'Name (Alias)'."""
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", entry.strip())
    if m and m.group(1).strip():
        return [m.group(1).strip(), m.group(2).strip()]
    return [entry.strip()]


def japanese_forms(entry: str) -> list[str]:
    return [f for f in entry_forms(entry) if JP.search(f)]


def latin_forms(entry: str) -> list[str]:
    return [f for f in entry_forms(entry) if re.search(r"[A-Za-z]", f) and not JP.search(f)]


# ---------------------------------------------------------------- gender
def gender_from_prose(body: str) -> str:
    """Gender stated by pronouns in the source text about this entry, or 'unknown'.

    Sentences about the actor who portrays the character are ignored, because they
    describe a different person. Both sides must not be mixed.
    """
    sentences = [s for s in re.split(r"(?<=[.!?。])\s+", body or "") if s and not _ACTOR.search(s)]
    text = " ".join(sentences)
    female = len(_EN_FEMALE.findall(text)) + text.count("她")
    male = len(_EN_MALE.findall(text)) + len(re.findall(r"(?<![其])他(?!們|们)", text))
    if female and not male:
        return "female"
    if male and not female:
        return "male"
    if female >= 2 * male and female >= 2:
        return "female"
    if male >= 2 * female and male >= 2:
        return "male"
    return "unknown"


def section_bodies(text: str) -> dict[str, str]:
    """Heading text -> body until the next heading of the same or higher level."""
    out: dict[str, str] = {}
    matches = list(HEADING.finditer(text or ""))
    for i, m in enumerate(matches):
        level = len(m.group(1))
        end = len(text)
        for n in matches[i + 1:]:
            if len(n.group(1)) <= level:
                end = n.start()
                break
        name = m.group(2).strip().strip('"').strip()
        out.setdefault(name.casefold(), text[m.end():end])
    return out


def _name_windows(text: str, names: list[str], width: int = 500) -> str:
    pieces = []
    for name in names:
        if not name or len(name) < 2:
            continue
        for m in re.finditer(re.escape(name), text or ""):
            pieces.append(text[m.start():m.start() + width])
            if len(pieces) >= 3:
                break
    return " ".join(pieces)


def gender_from_wikidata(lookup, names: list[str], series: str | None) -> str:
    """P21 of a Wikidata item that is clearly this character, else 'unknown'."""
    series_words = [w.casefold() for w in re.findall(r"[A-Za-z0-9]+", series or "") if len(w) > 2]
    for name in names:
        if not name or len(name) < 3:
            continue
        try:
            found = lookup._get("https://www.wikidata.org/w/api.php", {
                "action": "wbsearchentities", "search": name, "language": "en",
                "uselang": "en", "limit": 6, "format": "json",
            })
        except Exception:
            continue
        for item in found.get("search", []):
            label = (item.get("label") or "").strip()
            desc = (item.get("description") or "").casefold()
            if label.casefold() != name.casefold():
                continue
            if "family name" in desc or "given name" in desc or "surname" in desc:
                continue
            fictional = any(w in desc for w in ("character", "fictional", "protagonist"))
            in_series = bool(series_words) and any(w in desc for w in series_words)
            if not (fictional or in_series):
                continue
            try:
                ent = lookup._entity(item["id"])
            except Exception:
                continue
            for claim in (ent.get("claims") or {}).get("P21", []):
                val = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(val, dict) and val.get("id") in P21_GENDER:
                    return P21_GENDER[val["id"]]
    return "unknown"


def character_genders(
    characters: list[str],
    source_texts: list[str],
    lookup=None,
    series: str | None = None,
    use_wikidata: bool = True,
) -> list[dict[str, str]]:
    """One gender per saved character: from Wikidata P21, else from the source prose, else unknown."""
    sections: dict[str, str] = {}
    for text in source_texts:
        for k, v in section_bodies(text).items():
            sections.setdefault(k, v)
    out = []
    for entry in characters:
        forms = entry_forms(str(entry))
        gender = "unknown"
        origin = None
        if use_wikidata and lookup is not None:
            gender = gender_from_wikidata(lookup, latin_forms(str(entry)) or forms, series)
            if gender != "unknown":
                origin = "wikidata P21"
        if gender == "unknown":
            body = ""
            for f in forms:
                body = sections.get(f.casefold().strip('"'), "")
                if body:
                    break
            if not body:
                body = " ".join(_name_windows(t, forms) for t in source_texts)
            gender = gender_from_prose(body)
            if gender != "unknown":
                origin = "source text"
        item = {"character": str(entry), "gender": gender}
        if origin:
            item["stated_by"] = origin
        out.append(item)
    return out


# ---------------------------------------------------------------- terms
_QUOTED_GLOSS = re.compile(r"[\"“]([^\"“”\n]{2,40})[\"”]\s*[\(（]([^\)）]{1,80})[\)）]")
_INTRODUCED = re.compile(
    r"\b(?:called|named|labell?ed(?:\s+as)?|known as|referred to(?:\s+[\w\s]{0,40}?)?\s+as|dubbed)\s+(?:the\s+|a\s+|an\s+)?"
    r"[\"“]([^\"“”\n]{2,40})[\"”]",
    re.I,
)
_ALLCAPS = re.compile(r"\b[A-Z]{3,}(?:\s+[A-Z]{2,})*\b")
_COMMON_CAPS = {
    "DVD", "VHS", "COVID", "EST", "USA", "NHK", "BBC", "OST", "CGI", "OVA", "ONA", "TV", "THE", "AND",
    "ISBN", "III", "VII", "VIII", "XIII", "BLU", "RAY",
}
_SKIP_SECTION = re.compile(
    r"song|music|soundtrack|theme|discograph|broadcast|home video|release|reference|external|note|award|reception",
    re.I,
)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip(" .,;:\"'“”")


def _without_skipped_sections(text: str) -> str:
    """Drop song, release, and reference sections, which quote titles rather than lore terms."""
    matches = list(HEADING.finditer(text or ""))
    if not matches:
        return text or ""
    keep = [text[:matches[0].start()]]
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        if _SKIP_SECTION.search(m.group(2)):
            continue
        keep.append(text[m.start():end])
    return "".join(keep)


def extract_lore_terms(text: str, characters: list[str]) -> list[str]:
    """Series terms the source itself marks: a quoted name with its original-language form,
    a quoted name the text introduces as a label, and acronyms. Song and episode titles in
    quotation marks are not taken unless the source marks them that way."""
    text = _without_skipped_sections(text or "")
    char_names = set()
    for c in characters:
        for f in entry_forms(str(c)):
            char_names.add(f.casefold().strip('"“”'))
            for part in f.split():
                char_names.add(part.casefold())
    terms: list[str] = []

    def add(value: str) -> None:
        value = _clean(value)
        if len(value) < 2 or value.casefold() in char_names or split_base(value).casefold().strip('"“”') in char_names:
            return
        base = split_base(value).casefold()
        for i, t in enumerate(terms):
            tb = split_base(t).casefold()
            if tb == base or tb.rstrip("s") == base.rstrip("s"):
                # keep the form that carries the original-language spelling
                if "(" in value and "(" not in t:
                    terms[i] = value
                return
        terms.append(value)

    for m in _QUOTED_GLOSS.finditer(text or ""):
        gloss = m.group(2)
        if JP.search(gloss):
            original = gloss.split(",")[0].split(";")[0].strip()
            add(f"{m.group(1)} ({original})" if original else m.group(1))
    for m in _INTRODUCED.finditer(text or ""):
        add(m.group(1))
    for m in _ALLCAPS.finditer(text or ""):
        word = m.group(0)
        if word in _COMMON_CAPS or re.fullmatch(r"[IVXLCDM]+", word) or " " in word:
            continue
        after = text[m.end():m.end() + 40]
        before = text[max(0, m.start() - 24):m.start()]
        gloss = re.match(r"\s*[\(（]([^\)）]{1,60})[\)）]", after)
        introduced = re.search(r"abbreviated(?:\s+as)?\s*$|acronym\s*$|short for\s*$", before, re.I)
        if not ((gloss and JP.search(gloss.group(1))) or introduced):
            continue
        if gloss and JP.search(gloss.group(1)):
            original = gloss.group(1).split(",")[0].strip()
            add(f"{word} ({original})")
        else:
            add(word)
    return terms



_LABELLED = re.compile(
    r"(?:called|named|labell?ed(?:\s+as)?|known as|referred to(?:\s+[\w\s]{0,40}?)?\s+as|dubbed|"
    r"abbreviated(?:\s+as)?|acronym|short for)\s+(?:the\s+|a\s+|an\s+)?[\"“]?$",
    re.I,
)


def _occurrences(text: str, form: str):
    if not form:
        return
    if re.search(r"[A-Za-z]", form):
        pattern = re.compile(r"(?<![A-Za-z])" + re.escape(form) + r"(?![A-Za-z])", re.I)
    else:
        pattern = re.compile(re.escape(form))
    yield from pattern.finditer(text or "")


def _inside_parentheses(text: str, at: int) -> bool:
    open_at = max(text.rfind("(", 0, at), text.rfind("（", 0, at))
    if open_at < 0:
        return False
    close_before = max(text.rfind(")", 0, at), text.rfind("）", 0, at))
    return close_before < open_at


def term_presented_as_term(entry: str, texts: list[str]) -> bool:
    """True when a source presents this entry as a term, name, or abbreviation of the work.

    A quoted phrase counts when the source introduces it as a label, or glosses it with its
    original-language form. An all-caps word counts when the source abbreviates or glosses it,
    or uses it as a name in the running text. A phrase that appears only as the translated
    title of another work, only inside another work's original title, or only as a quoted
    phrase the source never presents as a label, is not a term of this title.
    """
    forms = [f for f in entry_forms(str(entry)) if f]
    if any(JP.search(f) for f in forms[1:]):
        # The entry itself carries the original-language form the source gave it.
        return True
    base = forms[0]
    seen = False
    for text in texts:
        text = text or ""
        for m in _occurrences(text, base):
            seen = True
            before = text[max(0, m.start() - 60):m.start()]
            after = text[m.end():m.end() + 60]
            if _LABELLED.search(before):
                return True
            gloss = re.match(r"[\"”]?\s*[\(（]([^\)）]{1,80})[\)）]", after)
            if gloss and JP.search(gloss.group(1)):
                return True
            quoted = m.start() > 0 and text[m.start() - 1] in "\"“"
            if quoted:
                continue
            if base.isupper() and _inside_parentheses(text, m.start()):
                # Inside a parenthetical original title, not used as a term in the text.
                continue
            if JP.search(base):
                return True
            if base.isupper():
                plain = [
                    o for o in _occurrences(text, base)
                    if o.group(0).isupper()
                    if not _inside_parentheses(text, o.start())
                    and not (o.start() > 0 and text[o.start() - 1] in '"“')
                ]
                if len(plain) >= 2:
                    return True
    if not seen:
        # No source text to judge from; keep what the lookup saved.
        return True
    return False


def drop_unrelated_terms(terms: list[str], texts: list[str]) -> tuple[list[str], list[str]]:
    kept, dropped = [], []
    for term in terms or []:
        (kept if term_presented_as_term(str(term), texts) else dropped).append(term)
    return kept, dropped


# ---------------------------------------------------------------- target-language forms
def _spaced(form: str) -> str:
    chars = [ch for ch in form if not ch.isspace()]
    return r"\s*".join(re.escape(ch) for ch in chars)


def translated_character(text: str, entry: str) -> str | None:
    """Target-language name written right before the original-language name in parentheses."""
    found: list[str] = []
    for jp in japanese_forms(entry):
        for m in re.finditer(_spaced(jp), text or ""):
            left = (text[:m.start()]).rstrip()
            if not left or left[-1] not in "(（":
                continue
            # The original name must be the whole parenthetical, or one comma-separated part of it.
            right = (text[m.end():]).lstrip()
            if not right or right[0] not in ")）,，,;；":
                continue
            before = left[:-1].rstrip()
            nm = re.search(r"([\u3400-\u9fff·]{1,16})$", before)
            if nm and nm.group(1) not in found:
                found.append(nm.group(1))
    if len(found) == 1:
        return found[0]
    return None


def translated_term(text: str, entry: str) -> str | None:
    """Target-language form written beside the source term, e.g. 「譯名」（Term） or Term（譯名）."""
    bases = set()
    for f in entry_forms(entry):
        if not f:
            continue
        bases.add(f)
        if re.search(r"[A-Za-z]$", f):
            bases.add(f + "s")
            if f.endswith("s"):
                bases.add(f[:-1])
    found: list[str] = []
    for base in bases:
        if not base:
            continue
        for m in re.finditer(r"(?<![A-Za-z])" + re.escape(base) + r"(?![A-Za-z])", text or "", re.I):
            left = text[max(0, m.start() - 30):m.start()]
            mm = re.search(r"[「『\"“]?\s*([\u3400-\u9fff]{1,16})\s*[」』\"”]?\s*[（(]\s*$", left)
            if mm and mm.group(1) not in found:
                found.append(mm.group(1))
            right = text[m.end():m.end() + 30]
            mm = re.match(r"\s*[（(]\s*[「『\"“]?\s*([\u3400-\u9fff]{1,16})", right)
            if mm and mm.group(1) not in found:
                found.append(mm.group(1))
    # A Japanese original form beside the term is not a translation into Chinese.
    found = [f for f in found if not KANA.search(f)]
    if len(found) == 1:
        return found[0]
    return None


def target_language_texts(lookup, page_titles: list[str], wiki_code: str) -> list[dict[str, str]]:
    """Target-language Wikipedia pages linked from the English pages."""
    lang = "zh" if wiki_code.startswith("zh") else wiki_code
    host = f"https://{lang}.wikipedia.org"
    titles: list[str] = []
    for title in page_titles:
        if not title:
            continue
        try:
            data = lookup._get("https://en.wikipedia.org/w/api.php", {
                "action": "query", "prop": "langlinks", "lllang": lang, "lllimit": 5,
                "redirects": 1, "titles": title, "format": "json",
            })
        except Exception:
            continue
        for page in ((data.get("query") or {}).get("pages") or {}).values():
            for link in page.get("langlinks") or []:
                if link.get("*") and link["*"] not in titles:
                    titles.append(link["*"])
    out = []
    for title in titles:
        params = {
            "action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
            "titles": title, "format": "json",
        }
        if wiki_code in {"zh-hant", "zh-hans", "zh-hk", "zh-tw"}:
            params["variant"] = wiki_code
        try:
            data = lookup._get(host + "/w/api.php", params)
        except Exception:
            continue
        page = next(iter(((data.get("query") or {}).get("pages") or {}).values()), {})
        text = page.get("extract") or ""
        if text:
            out.append({"title": page.get("title", title), "url": host + "/wiki/" + title.replace(" ", "_"), "text": text})
    return out


def translated_forms(texts: list[str], groups: dict[str, list[str]]) -> dict[str, list[dict[str, str]]]:
    result: dict[str, list[dict[str, str]]] = {"characters": [], "places": [], "terms": []}
    for kind in ("characters", "places", "terms"):
        for entry in groups.get(kind) or []:
            base = split_base(str(entry))
            hit = None
            for text in texts:
                hit = translated_character(text, str(entry)) if kind == "characters" else translated_term(text, str(entry))
                if not hit and kind != "characters":
                    hit = translated_character(text, str(entry))
                if hit:
                    break
            if hit and hit != base:
                result[kind].append({"source": base, "translated": hit})
    return result
