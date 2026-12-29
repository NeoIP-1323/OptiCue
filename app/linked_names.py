"""Cross-check names against language editions already fetched for the selected work."""
from __future__ import annotations

import re
from collections import defaultdict
from os.path import commonprefix

from .japanese import HONORIFICS, normalize_reading, subtitle_reading
from .research_pages import site_lang

# Cast credits in linked articles often give the original family/given name,
# the reading in the same order and the actor. Parse only the role before ':'.
_KANJI = r"[\u3400-\u9fff々]"
_ROMAN = r"[A-Za-zÀ-ž'’\-]+"
_CAST = re.compile(
    rf"^\s*[*#•-]?\s*({_ROMAN})\s+({_ROMAN})\s*[(（]"
    rf"({_KANJI}{{1,5}})\s+({_KANJI}{{1,5}})[,，]\s*({_ROMAN})\s+({_ROMAN})[)）]\s*[:：]"
    rf"(?:[^()（）]{{1,72}}[(（]({_KANJI}{{1,5}}\s*{_KANJI}{{1,5}})[,，)）])?"
)
_CREDIT = re.compile(rf"^\s*[*#•-]?\s*({_KANJI}{{1,5}}\s*{_KANJI}{{1,5}})\s*[（(]\s*"
                     rf"({_KANJI}{{1,5}}\s*{_KANJI}{{1,5}})\s*(?:飾演?|饰演?)\s*[）)]")
_LABEL = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Za-z]{2,25}(?![A-Za-z0-9_])")
_ADDRESS = re.compile(r"(" + "|".join(map(re.escape, HONORIFICS)) + r")")
_BILINGUAL = re.compile(rf"^({_KANJI}{{2,10}})([A-Z][A-Za-z]{{2,25}})\s*[(（]"
                        rf"({_KANJI}{{1,8}}[ァ-ヺー]{{3,32}})[,，)）]")


def _compact(text):
    return "".join(text.split())


def spoken_name_forms(document, words):
    """Protect attested kana in timing decisions without rewriting speech.

    A cast name may be written in kanji while the recognizer returns one
    kana per token. Match only a unique credit reading used with an honorific.
    """
    from .segmentation import join_units

    readings = defaultdict(set)
    for pair in (document.get("translations") or {}).get("characters", []):
        if pair.get("reading") and pair.get("reading_url") and pair.get("evidence_url"):
            readings[normalize_reading(pair["reading"])].add(pair["source"])
    if not readings:
        return []
    text = join_units(w["text"] for w in words)
    forms = set()
    for match in _ADDRESS.finditer(text):
        before = text[max(0, match.start() - 10):match.start()]
        kana = re.search(r"[ぁ-ゖァ-ヺー]{3,}$", before)
        if not kana:
            continue
        candidates = []
        for start in range(kana.start(), len(before) - 2):
            form = before[start:]
            if len(readings.get(subtitle_reading(form), ())) == 1:
                candidates.append(form)
        if len(candidates) == 1:
            forms.update((candidates[0], candidates[0] + match[0]))
    return sorted(forms)


def _cast_pairs(source, english, target):
    """Same role in the target credits, or same actor and a matching name part.

    A romanized cast list supplies explicit name boundaries and pronunciations.
    Do not infer these from a prefix, relative list position or phonetic proximity.
    """
    credits = defaultdict(set)
    for line in target["text"].splitlines():
        if row := _CREDIT.match(line):
            credits[_compact(row[2])].add(_compact(row[1]))
    source_text = _compact(source["text"])
    target_text = _compact(target["text"])
    for line in english["text"].splitlines():
        row = _CAST.match(line)
        if not row or any(normalize_reading(row[i]) != normalize_reading(row[j]) for i, j in ((1, 6), (2, 5))):
            continue
        family, given = row[3], row[4]
        original = family + given
        if original not in source_text:
            continue
        matches = {original} if original in target_text else set()
        if row[7]:
            matches.update(
                name for name in credits.get(_compact(row[7]), ())
                if len(name) == len(original) and (name.startswith(family) or name.endswith(given))
            )
        if len(matches) != 1:
            continue
        translated = matches.pop()
        yield original, translated, None
        for part, form, reading in (
            (family, translated[:len(family)], row[5]), (given, translated[len(family):], row[6])
        ):
            # One-character fragments, particularly common verbs, are unsafe
            # as standalone glossary entries.
            if len(part) >= 2:
                yield part, form, normalize_reading(reading)


def _target_labels(english, target):
    """A target article can explicitly retain Latin names even in CJK prose."""
    heading = set(_LABEL.findall(english.get("title") or ""))
    labels = set(_LABEL.findall(english["text"]))
    for match in _LABEL.finditer(target["text"]):
        name = match.group()
        previous = target["text"][max(0, match.start() - 1):match.start()]
        if name in heading or (name in labels and re.fullmatch(_KANJI, previous)):
            yield name


def _role_pairs(source, target, cast):
    """Link aliases only when multiple credits demonstrate the same naming pattern.

    A bilingual heading supplies a label and its original spelling. To learn
    more aliases in that group, require an explicit 'person / alias' in the
    original and the same person's credited role in the localized edition.
    """
    lines = [line.strip() for line in target["text"].splitlines() if line.strip()]
    groups = defaultdict(set)
    for line in lines:
        match = _BILINGUAL.match(line)
        if match and match[3] in source["text"]:
            groups[match[1]].add((match[3], match[2]))
    for prefix, headings in groups.items():
        if len(headings) < 2:
            continue
        root = commonprefix([name for name, _ in headings])
        if len(root) < 2:
            continue
        # The same repeated role description must connect at least two
        # bilingual headings to credits before extending to other people.
        descriptions = defaultdict(set)
        pattern = re.compile(re.escape(prefix) + r"([A-Z][A-Za-z]{2,25})(的[^。！？]{1,12})[。.]?")
        for i, line in enumerate(lines[:-1]):
            alias = pattern.fullmatch(lines[i + 1])
            if _CREDIT.match(line) and alias and any(label == alias[1] for _, label in headings):
                descriptions[alias[2]].add(alias[1])
        for i, line in enumerate(lines[:-1]):
            credit = _CREDIT.match(line)
            if not credit:
                continue
            alias = pattern.fullmatch(lines[i + 1])
            if alias and len(descriptions[alias[2]]) >= 2:
                for original, translated, reading in cast:
                    if reading or translated != _compact(credit[1]):
                        continue
                    relation = re.escape(original) + r"\s*[/／]\s*(" + re.escape(root) + r"[ァ-ヺー]{3,24})"
                    for name in re.findall(relation, source["text"]):
                        yield name[len(root):], alias[1]
        for name, label in headings:
            if len(name) >= len(root) + 3:
                yield name[len(root):], label


_ROLE = r"[\u3400-\u9fff々ぁ-んァ-ヶー]"
_CAST_LINE = re.compile(
    rf"^\s*[*•]\s*({_ROLE}{{2,10}})(?:\s*[/／]\s*[^-]{{1,60}})?\s+[-－–]\s+"
    rf"({_ROLE}{{2,12}})(?:$|\s|[（(])"
)
_FURIGANA = re.compile(
    rf"^\s*({_ROLE}{{1,5}})\s+({_ROLE}{{1,6}})[（(]([ぁ-んァ-ヶー]{{1,14}})\s+([ぁ-んァ-ヶー]{{1,14}})[)）]"
)
_BIO = re.compile(
    rf"^({_ROMAN})\s+({_ROMAN})\s+[(（]({_ROLE}{{1,5}})\s+({_ROLE}{{1,6}}),\s*"
    rf"({_ROMAN})\s+({_ROMAN})[)）]\s+(?:is|was)\b"
)
_BIO_SUBJECT = re.compile(
    r"^(?:(?:as (?:a|an|the) [^,.;:!?]{1,100}|later|initially|however),\s+)?(she|he|her|his)\b", re.I
)


def _biography_gender(lead: str) -> str:
    """Only accept a continuous subject after the character's verified introduction."""
    from .background_facts import _ACTOR

    intro, *sentences = re.split(r"(?<=[.!?。])\s+", lead)
    if _ACTOR.search(intro):
        return "unknown"
    # Objects and quotations in the introductory clause may refer to other
    # people. Once the subject changes, later pronouns are unsafe too.
    gender = "unknown"
    for sentence in sentences:
        match = _BIO_SUBJECT.match(sentence)
        if not match or _ACTOR.search(sentence):
            break
        subject = "female" if match[1].casefold() in {"she", "her"} else "male"
        if gender not in {"unknown", subject}:
            return "unknown"
        gender = subject
    return gender


def _roles_by_actor(page):
    cast = defaultdict(set)
    for line in page["text"].splitlines():
        if m := _CAST_LINE.match(line):
            cast[m[2]].add(m[1])
    return cast


def _parallel_brand(source, target, pages):
    """A localized article may print a brand and the original title on adjacent lines."""
    original = (source.get("title") or "").strip()
    m = re.match(r"^([ァ-ヺー]{3,18}?)\s*[-–—－ー:：]\s*[\u3400-\u9fff]", original)
    if not m:
        return
    name = m[1]
    reading = subtitle_reading(name)
    lines = [line.strip() for line in target["text"].splitlines()[:8] if line.strip()]
    for first, second in zip(lines, lines[1:]):
        token = re.match(r"^([a-zA-ZΑ-Ωα-ω]{4,24})\s*[-–—－ー:：]\s*[\u3400-\u9fff]", first)
        if not token or re.sub(r"[\s:：ー—－–-]", "", second) != re.sub(r"[\s:：ー—－–-]", "", original):
            continue
        printed = token[1]
        # A stylized symbol is safe only if both articles actually print it
        # and every Latin letter agrees with the spoken title.
        if (len(printed) == len(reading) and sum(not c.isascii() for c in printed) <= 1
                and all(not c.isascii() or c.lower() == r for c, r in zip(printed, reading))
                and (printed.isascii() or any(
                    p.get("language") == "ja" and name in (p.get("title") or "")
                    and p.get("role") in ("uploaded_title", "chosen_page", "linked_series")
                    and printed.casefold() in (p.get("text") or "").casefold() for p in pages
                ))):
            return name, printed


def _linked_cast(document, pages, candidates):
    """Pair role credits by performer within one edition, then attach explicit readings.

    A film can have its own credits but describe the readings and identities
    only in a linked series. Require the written full name to agree across them.
    """
    from .background_facts import section_bodies

    readings = defaultdict(set)
    bios = defaultdict(set)
    for p in pages:
        if not p.get("url") or not p.get("text"):
            continue
        if p.get("language") == "ja":
            for line in p["text"].splitlines():
                if m := _FURIGANA.match(line):
                    readings[m[1]+m[2]].add((m[1], m[2], subtitle_reading(m[3]), subtitle_reading(m[4]), p["url"]))
        if p.get("role") == "character_list" and p.get("language") == "en":
            for heading, body in section_bodies(p["text"]).items():
                m = _BIO.match(body.strip())
                if not m or heading != f"{m[1]} {m[2]}".casefold():
                    continue
                if any(normalize_reading(m[i]) != normalize_reading(m[j]) for i,j in ((1,6),(2,5))):
                    continue
                full = m[3]+m[4]
                readings[full].add((m[3], m[4], normalize_reading(m[5]), normalize_reading(m[6]), p["url"]))
                # Only use the character's own opening description, never actor metadata.
                gender = _biography_gender(body.strip().splitlines()[0][:600])
                if gender in {"female", "male"}:
                    bios[full].add((gender, p["url"]))
    credits = defaultdict(dict)
    for role in ("uploaded_title", "chosen_page", "linked_series"):
        versions = {p["language"]: p for p in pages if p.get("role") == role
                    and p.get("language") and p.get("url") and p.get("text")}
        if not {"ja", "zh"} <= versions.keys():
            continue
        source, target_page = versions["ja"], versions["zh"]
        jp, zh = _roles_by_actor(source), _roles_by_actor(target_page)
        # A translated cast list may print the original name in parentheses
        # even if the performer's stage name differs between editions.
        roles_in_source = {name for names in jp.values() for name in names}
        for match in re.finditer(
            rf"^({_ROLE}{{2,10}})[(（]({_ROLE}{{2,10}})[)）]\s*[(（][^()\n（）]{{1,40}}[飾饰]",
            target_page["text"], re.M
        ):
            if match[2] in roles_in_source and readings[match[2]]:
                credits[match[2]][match[1]] = (source["url"], target_page["url"])
        for actor in sorted(jp.keys() & zh.keys()):
            if len(jp[actor]) != 1 or len(zh[actor]) != 1:
                continue
            name, form = next(iter(jp[actor])), next(iter(zh[actor]))
            if not readings[name] or not set(name).intersection(form):
                continue
            credits[name][form] = (source["url"], target_page["url"])

    for full in sorted(credits):
        if len(credits[full]) != 1 or len({r[:4] for r in readings[full]}) != 1:
            continue
        translated, (role_url, url) = next(iter(credits[full].items()))
        family, given, f_read, g_read, ref = sorted(readings[full])[0]
        if not f_read or not g_read:
            continue
        pieces = [(full, translated, f_read + g_read, "full")]
        # Never guess where to divide a localized name of a different shape.
        if len(full) == len(translated) and (translated.startswith(family) or translated.endswith(given)):
            pieces.extend([(family, translated[:len(family)], f_read, "family"),
                           (given, translated[len(family):], g_read, "given")])
        for part, form, reading, kind in pieces:
            if len(part) < 2:
                continue
            pair = dict(source=part, translated=form, reading=reading, reading_url=ref,
                        role_url=role_url, evidence_url=url, credit=full, part=kind)
            # A localized credit in the film is stronger than a spelling
            # inferred solely from a mention in a series article.
            candidates[part][form, reading] = pair
        if len({g for g, _ in bios[full]}) == 1:
            gender, url = sorted(bios[full])[0]
            data = document.setdefault("character_genders", [])
            if not any(row.get("gender") == gender and _compact(row["character"]) == full for row in data):
                data.append({"character": full, "gender": gender, "stated_by": url})


def add_linked_names(document, pages, spoken, target):
    """Add only evidence from the same work and role, with traceable URLs."""
    target_lang = site_lang(target)
    if target_lang != "zh" or site_lang(spoken) != "ja":
        return
    candidates = defaultdict(dict)
    roles = defaultdict(dict)
    labels = {}
    for role in ("chosen_page", "uploaded_title", "linked_series"):
        versions = {p["language"]: p for p in pages if p.get("role") == role and p.get("language")
                    and p.get("text") and p.get("url")}
        if {"ja", "zh"} <= versions.keys():
            match = _parallel_brand(versions["ja"], versions["zh"], pages)
            if match:
                name, form = match
                roles[name][form] = {"source": name, "translated": form, "evidence_url": versions["zh"]["url"],
                                     "role_url": versions["ja"]["url"]}
        if not {"en", "zh"} <= versions.keys():
            continue
        english, localized = versions["en"], versions["zh"]
        url = localized["url"]
        for name in _target_labels(english, localized):
            labels.setdefault(name, url)
        if "ja" in versions:
            cast = list(_cast_pairs(versions["ja"], english, localized))
            for original, translated, reading in cast:
                pair = {"source": original, "translated": translated, "evidence_url": url,
                        "reading_url": english["url"]}
                if reading:
                    pair["reading"] = reading
                candidates[original][translated, reading] = pair
            for original, form in _role_pairs(versions["ja"], localized, cast):
                roles[original][form] = {"source": original, "translated": form, "evidence_url": url,
                                         "role_url": versions["ja"]["url"]}

    if roles:
        terms = document.setdefault("translations", {}).setdefault("terms", [])
        known = {pair["source"] for pair in terms}
        for original, choices in roles.items():
            if len(choices) == 1 and original not in known and len(terms) < 80:
                pair = next(iter(choices.values()))
                labels.setdefault(pair["translated"], pair["evidence_url"])
                terms.append(pair)

    if labels:
        document["target_spellings"] = [
            {"form": name, "evidence_url": labels[name]} for name in list(labels)[:24]
        ]
    direct = defaultdict(dict)
    _linked_cast(document, pages, direct)
    candidates.update(direct)
    if not candidates:
        return
    pairs = document.setdefault("translations", {}).setdefault("characters", [])
    existing = {_compact(pair["source"]): pair for pair in pairs}
    for original, choices in candidates.items():
        if len(choices) != 1:
            continue
        pair = next(iter(choices.values()))
        if original in existing:
            if pair["translated"] == existing[original]["translated"]:
                existing[original].update(pair)
        elif len(pairs) < 180:
            pairs.append(pair)
