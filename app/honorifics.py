"""Audit gendered forms of neutral Japanese address in the final Chinese track."""
from __future__ import annotations

import re

from .japanese import find_japanese_name_spans, normalize_reading, subtitle_reading
from .languages import source_is_japanese
from .support import split_entry, translation_pairs


ADDRESS_GUIDANCE = (
    " Japanese さん is gender-neutral. For a verified female character use 小姐 or 女士 as appropriate, "
    "never 先生. Use 先生 for a verified male character. If gender is unknown, ambiguous or nonbinary, "
    "use a natural neutral address such as the name alone. Do not guess from spelling, voice or occupation. "
    "Keep an actual professional title distinct from さん."
)

_TITLE = re.compile(r"先生|女士|小姐")
_GENDER = {"female": "female", "male": "male", "transgender female": "female", "transgender male": "male"}


def address_index(document):
    """Index only explicit names and name parts. Never derive gender from pronunciation."""
    if not document or document.get("status") != "saved":
        return {}, {}, {}
    translated = {}
    for pair in translation_pairs(document):
        if pair["kind"] == "characters":
            translated.setdefault(pair["source"], set()).add(pair["translated"])
    identities = {}
    for entry in document.get("character_genders") or []:
        if not isinstance(entry, dict) or not entry.get("character"):
            continue
        gender = str(entry.get("gender") or "unknown").casefold()
        for form in split_entry(str(entry["character"])):
            if not form:
                continue
            whole = "".join(form.split())
            values, parts = identities.setdefault(whole, (set(), set()))
            # An earlier unknown entry for the same full identity can be
            # superseded by linked facts. Conflicting facts stay ambiguous.
            if gender != "unknown":
                values.add(gender)
            parts.add(whole)
            if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", form):
                parts.update(part for part in form.split() if len(part) >= 2)
    genders = {}
    for values, parts in identities.values():
        for part in parts:
            genders.setdefault(part, set()).update(values or {"unknown"})
    # Reuse only explicit cast boundaries from the same linked role. Two cast
    # members can share a surname, in which case it must remain ambiguous.
    readings = {}
    for pair in (document.get("translations") or {}).get("characters") or []:
        if pair.get("part") not in {"given", "family"} or not pair.get("evidence_url"):
            continue
        credit, part = pair.get("credit"), pair.get("source")
        if credit and part and (credit.startswith(part) or credit.endswith(part)):
            genders.setdefault(part, set()).update(genders.get(credit, {"unknown"}))
            if pair.get("reading_url") and pair.get("reading"):
                readings.setdefault(normalize_reading(pair["reading"]), set()).add(part)
    return genders, translated, readings


def _aligned(name, before, translated):
    """The target name must touch the title. A reading match can locate a title, never replace a name."""
    tail = before.rstrip()
    if any(tail.endswith(form) for form in {name, *translated.get(name, ())}):
        return True
    latin = re.search(r"[A-Za-z]{3,}$", tail)
    part = latin[0] if latin else tail[-len(name):]
    if not latin and not re.fullmatch(r"[\u3400-\u9fff]{2,8}", part):
        return False
    reading = subtitle_reading(name)
    return bool(reading and reading == (normalize_reading(part) if latin else subtitle_reading(part)))


def check_honorifics(cues, document, spoken, target):
    """Modify only a single aligned address. Return corrections suitable for the review queue."""
    if target not in {"zh-Hant", "zh-Hans"}:
        return []
    genders, translated, readings = address_index(document)
    records = []
    for cue in cues:
        source = (cue.get("corrected_text") or cue.get("source_text") or cue.get("original_text") or "")
        text = cue.get("text") or ""
        if "さん" not in source or not source_is_japanese(spoken, source) or not _TITLE.search(text):
            continue
        names = [part["text"] for part in find_japanese_name_spans(source) if part["suffix"] == "さん"]
        if not names:
            continue
        titles = list(_TITLE.finditer(text))
        match = titles[0]
        name = names[0]
        # An independently resolved spelling may differ from the transcript.
        # Only use the title evidence when the final target name is exact.
        if name not in genders and readings:
            possible = readings.get(subtitle_reading(name), set())
            if len(possible) == 1:
                part = next(iter(possible))
                if any(text[:match.start()].rstrip().endswith(s) for s in translated.get(part, ())):
                    name = part
        ok = (len(titles) == 1 and source.count("さん") == 1 and "先生" not in source
              and _aligned(name, text[:match.start()], translated))
        genders_found = genders.get(name, set())
        gender = _GENDER.get(next(iter(genders_found))) if ok and len(genders_found) == 1 else None
        if ((gender == "female" and match[0] in {"女士", "小姐"})
                or (gender == "male" and match[0] == "先生")):
            continue
        record = {"cue_id": cue["id"], "original": text, "support_entry": name}
        if ok:
            replacement = {"female": "小姐", "male": "先生"}.get(gender, "")
            before = text[:match.start()]
            if not replacement:
                before = before.rstrip()
            corrected = before + replacement + text[match.end():]
            cue["text"] = corrected
            records.append({**record, "kind": "grammar_change", "corrected": corrected,
                            "reason": "Matched さん to the researched character" if replacement else
                                      "Kept a neutral address because さん does not specify gender"})
        if not gender:
            records.append({**record, "kind": "grammar_flag", "corrected": None,
                            "reason": "Check this form of address. The character or gender is unconfirmed."})
    return records
