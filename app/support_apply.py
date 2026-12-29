"""Apply researched names, terms, translated forms, and gender to subtitle text.

Reading comparison uses the existing Japanese reading functions and their existing
thresholds. The language model is also given the readings so it can match a misheard
spoken form that code does not treat as close enough.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .japanese import (
    has_japanese,
    subtitle_reading,
)
from .support import split_entry, translation_pairs
from .honorifics import address_index


def compound_guidance(document, source, target):
    """Identify the attested part of a run of loanwords without a static brand list."""
    if not document or document.get("status") != "saved" or target not in {"zh-Hans", "zh-Hant"}:
        return []
    groups = re.findall(r"[ァ-ヺー]{5,48}", source)
    if not groups:
        return []
    entries = (document.get("translations") or {}).get("terms", [])
    hints = []
    for group in groups:
        if any(pair.get("source") == group for pair in entries):
            continue
        matches = set()
        for pair in entries:
            name, label = pair.get("source") or "", pair.get("translated") or ""
            if (not pair.get("role_url") or not pair.get("evidence_url")
                    or not re.fullmatch(r"[ァ-ヺー]{3,}", name) or not re.fullmatch(r"[A-Za-zΑ-Ωα-ω]{3,}", label)):
                continue
            if (group.startswith(name) or group.endswith(name)) and len(group) - len(name) >= 2:
                matches.add((name, label, group.replace(name, "", 1)))
        if len(matches) == 1:
            name, label, rest = matches.pop()
            hints.append({"verified_source": name, "keep": label, "translate_into_chinese": rest})
    return hints


def _gender_map(document: dict[str, Any] | None) -> dict[str, str]:
    genders, _, _ = address_index(document)
    return {name.casefold(): next(iter(values)) if len(values) == 1 else "unknown"
            for name, values in genders.items()}


def _gender_for(entry: str, genders: dict[str, str]) -> str:
    values = {genders.get("".join(form.split()).casefold()) for form in split_entry(entry) if form}
    values.discard(None)
    return next(iter(values)) if len(values) == 1 else "unknown"


def _part_translations(entry: str, translated: str) -> list[dict[str, str]]:
    """Surname and given-name pairs when the Japanese name and the translated name split the same way."""
    jp = None
    for form in [split_entry(entry)[0], split_entry(entry)[1] or ""]:
        if form and re.search(r"[\u3040-\u30ff\u3400-\u9fff]", form) and " " in form.strip():
            jp = form.strip()
            break
    if not jp or not translated or " " in translated.strip():
        # translated full names in Chinese are usually unspaced
        if not jp:
            return []
    parts = jp.split()
    if len(parts) != 2:
        return []
    zh = translated.strip()
    if not re.fullmatch(r"[\u3400-\u9fff]+", zh):
        return []
    if len(zh) != sum(len(p) for p in parts):
        return []
    cut = len(parts[0])
    return [
        {"source": parts[0], "translated": zh[:cut]},
        {"source": parts[1], "translated": zh[cut:]},
    ]


def glossary_entries(document: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Support entries with readings, gender, and official translated forms."""
    if not document or document.get("status") != "saved":
        return []
    genders = _gender_map(document)
    translated_by_source: dict[str, str] = {}
    for p in translation_pairs(document):
        translated_by_source.setdefault(p["source"].casefold(), p["translated"])
        translated_by_source.setdefault(split_entry(p["source"])[0].casefold(), p["translated"])
    entries: list[dict[str, Any]] = []
    for kind in ("characters", "places", "terms"):
        for entry in document.get(kind) or []:
            entry = str(entry)
            base, alias = split_entry(entry)
            item: dict[str, Any] = {"entry": entry, "kind": kind, "name": base}
            if alias:
                item["alias"] = alias
            forms = [base] + ([alias] if alias else [])
            readings = {}
            for f in forms:
                if has_japanese(f):
                    readings[f] = subtitle_reading(f)
                    for part in f.split():
                        if len(part) >= 2:
                            readings[part] = subtitle_reading(part)
            if readings:
                item["readings"] = readings
            tr = translated_by_source.get(base.casefold()) or translated_by_source.get(entry.casefold())
            if not tr and alias:
                tr = translated_by_source.get(alias.casefold())
            if not tr:
                def _tight(value: str) -> str:
                    return "".join(str(value or "").split()).casefold()
                wanted = {_tight(base), _tight(entry)}
                if alias:
                    wanted.add(_tight(alias))
                for src_name, translated in translated_by_source.items():
                    if _tight(src_name) in wanted:
                        tr = translated
                        break
            if tr:
                item["translated"] = tr
                parts = _part_translations(entry, tr)
                if parts:
                    item["translated_parts"] = parts
            if kind == "characters":
                item["gender"] = _gender_for(entry, genders)
            entries.append(item)
    # A translation pair whose source is not one of the saved entries is still a researched form.
    linked = set()
    for item in entries:
        for key in (item.get("name"), item.get("entry"), item.get("alias")):
            if key:
                linked.add("".join(str(key).split()).casefold())
    for p in translation_pairs(document):
        src = str(p.get("source") or "").strip()
        tr = str(p.get("translated") or "").strip()
        if not src or not tr or "".join(src.split()).casefold() in linked:
            continue
        item = {"entry": src, "kind": p.get("kind") or "characters", "name": src, "translated": tr}
        if has_japanese(src):
            item["readings"] = {src: subtitle_reading(src)}
        if item["kind"] == "characters":
            item["gender"] = _gender_for(src, genders)
        entries.append(item)
        linked.add("".join(src.split()).casefold())
    return entries


def support_view(document: dict[str, Any] | None, include_readings: bool = True) -> dict[str, Any]:
    if not document or document.get("status") != "saved":
        return {"status": "skipped", "note": "No support document. Flag suspicious names; do not replace them."}
    view = {
        "title": document.get("title"),
        "entries": glossary_entries(document) if include_readings else [
            {k: v for k, v in item.items() if k != "readings"} for item in glossary_entries(document)
        ],
        "note": (
            "Only use a reference when the source and context identify the same person or term. "
            "Similar sounds alone are insufficient. Preserve uncertainty instead of guessing."
        ),
    }
    if include_readings:
        # Printed readings in bilingual credits are stronger than guessed
        # readings of written names. Keep them local to this work.
        readings = {p["source"]: p["reading"] for p in
                    (document.get("translations") or {}).get("characters", [])
                    if p.get("reading") and p.get("reading_url") and p.get("source")}
        for entry in view["entries"]:
            name = entry["name"]
            if name in readings:
                entry["readings"] = {name: readings[name]}
        labels = [item["form"] for item in document.get("target_spellings", [])
                  if item.get("form") and item.get("evidence_url")]
        if labels:
            view["target_spellings"] = labels
    if document.get("world") or document.get("lore"):
        view["lore"] = document.get("lore") or document.get("world")
    return view


def window_support(view: dict[str, Any], cues, budget: int = 2400) -> dict[str, Any]:
    """Keep nearby matches ahead of background when a title has a long cast list."""
    if not view.get("entries") and not view.get("lore") and not view.get("target_spellings"):
        return view
    text = " ".join(str(c.get(key) or "") for c in cues for key in ("source_text", "text"))
    folded = "".join(text.split()).casefold()
    reading = subtitle_reading(text) if has_japanese(text) and any(
        item.get("readings") for item in view.get("entries", [])
    ) else ""
    ranked = []
    for item in view.get("entries", []):
        forms = ["".join(str(item.get(key) or "").split()).casefold() for key in ("name", "alias", "translated")]
        if any(form and form in folded for form in forms):
            ranked.append((0, item))
        elif reading and any(len(form) >= 2 and len(r) >= 3 and r in reading
                             for form, r in item.get("readings", {}).items()):
            ranked.append((1, item))
    entries = []
    result = {**view, "entries": entries}
    labels = result.pop("target_spellings", [])
    if labels and re.search(r"[\u30a1-\u30faー]{3,}", text):
        selected = []
        for name in labels:
            if len(name) + 4 <= min(220, budget // 4):
                selected.append(name)
                budget -= len(name) + 4
        if selected:
            result["target_spellings"] = selected
    if view.get("lore"):
        result["lore"] = str(view["lore"])[:min(480, budget // 4)]
        budget -= len(result["lore"])
    for _, item in sorted(ranked, key=lambda pair: pair[0]):
        cost = len(json.dumps(item, ensure_ascii=False))
        if cost <= budget:
            entries.append(item)
            budget -= cost
    return result


