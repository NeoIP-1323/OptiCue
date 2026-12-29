"""The short support document: format, parsing of entries, and validation against fetched sources."""
from __future__ import annotations

import re
from typing import Any

LISTS = ("characters", "places", "terms")
_ALIAS = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")


def split_entry(entry: str) -> tuple[str, str | None]:
    """'Character B (Nickname B)' -> ('Character B', 'Nickname B')."""
    m = _ALIAS.match(entry.strip())
    if m and m.group(1).strip():
        return m.group(1).strip(), m.group(2).strip()
    return entry.strip(), None


def skipped_document(job_id: str, reason: str, title: str | None = None) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "status": "skipped",
        "title": title or None,
        "characters": [],
        "places": [],
        "terms": [],
        "source": None,
        "skip_reason": reason,
    }


def _norm(text: str) -> str:
    text = text.casefold()
    text = re.sub(r"[\u2018\u2019\u02bc]", "'", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()



def _is_translated_form(alias: str, source: dict) -> bool:
    translated = set()
    for pairs in (source.get("translations") or {}).values():
        for pair in pairs or []:
            value = str(pair.get("translated") or "").strip()
            if value:
                translated.add(_norm(value))
    return _norm(alias) in translated


def appears_in(name: str, haystack: str) -> bool:
    name = _norm(name)
    if not name:
        return False
    return name in _norm(haystack)


def support_forms(document: dict[str, Any] | None) -> list[dict[str, str]]:
    """Every spelling the check may use: entry, base name, and alias, with the entry it came from."""
    forms: list[dict[str, str]] = []
    if not document or document.get("status") != "saved":
        return forms
    for kind in LISTS:
        for entry in document.get(kind) or []:
            base, alias = split_entry(str(entry))
            forms.append({"form": base, "entry": str(entry), "kind": kind})
            if alias:
                forms.append({"form": alias, "entry": str(entry), "kind": kind})
            # A character is often called by one part of the full name, e.g. "Cloud" for "Cloud Strife".
            for full in [base] + ([alias] if alias else []):
                parts = full.split()
                if len(parts) > 1:
                    for part in parts:
                        if len(part) >= 3 and not any(f["form"].casefold() == part.casefold() for f in forms):
                            forms.append({"form": part, "entry": str(entry), "kind": kind})
    return forms


def translation_pairs(document: dict[str, Any] | None) -> list[dict[str, str]]:
    pairs: list[dict[str, str]] = []
    if not document or document.get("status") != "saved":
        return pairs
    translations = document.get("translations") or {}
    for kind in LISTS:
        for p in translations.get(kind) or []:
            if p.get("source") and p.get("translated"):
                pairs.append({"source": p["source"], "translated": p["translated"], "kind": kind})
    return pairs


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    out = []
    for v in value:
        if isinstance(v, dict):
            v = v.get("name") or v.get("term") or v.get("source") or ""
        v = str(v).strip()
        if v and v not in out:
            out.append(v)
    return out


class DocumentRejected(ValueError):
    pass


def build_document(
    job_id: str,
    payload: dict[str, Any],
    sources: dict[str, dict[str, Any]],
    target_language: str,
    include_translations: bool,
) -> dict[str, Any]:
    """Validate the agent's document. Names must appear in a fetched source; translated forms must be given by the lookup."""
    source_ref = str(payload.get("source") or "").strip()
    if not sources:
        raise DocumentRejected("No source has been fetched yet. Call fetch_source first.")
    source = None
    for key, src in sources.items():
        if source_ref and source_ref in {key, src.get("url"), src.get("title")}:
            source = src
            break
    if source is None:
        if len(sources) == 1 and not source_ref:
            source = next(iter(sources.values()))
        else:
            raise DocumentRejected(
                "source must be the URL or id of a fetched source: " + ", ".join(s.get("url", k) for k, s in sources.items())
            )
    text = source.get("validation_text") or source.get("text", "")
    doc: dict[str, Any] = {
        "job_id": job_id,
        "status": "saved",
        "title": str(payload.get("title") or source.get("title") or "").strip() or None,
        "characters": [],
        "places": [],
        "terms": [],
        "source": source.get("url"),
        "skip_reason": None,
    }
    rejected: list[str] = []
    for kind in LISTS:
        for entry in _as_list(payload.get(kind)):
            base, alias = split_entry(entry)
            if not appears_in(base, text):
                rejected.append(entry)
                continue
            if alias and not appears_in(alias, text):
                entry = base  # drop an alias that the source does not contain
            elif alias and _is_translated_form(alias, source):
                entry = base  # a translated form is not an alias of the source spelling
            doc[kind].append(entry)
    kept = sum(len(doc[kind]) for kind in LISTS)
    if rejected and kept == 0:
        raise DocumentRejected(
            "These entries do not appear in the fetched source and were not saved: "
            + ", ".join(rejected)
            + ". Save only characters, places, and terms found in the source."
        )
    if include_translations:
        doc["target_language"] = target_language
        doc["translations"] = {k: [] for k in LISTS}
        raw = payload.get("translations") or {}
        if isinstance(raw, list):  # tolerate a flat list of pairs
            flat = raw
            raw = {k: [] for k in LISTS}
            for p in flat:
                if isinstance(p, dict):
                    raw["characters"].append(p)
        # A translated form is kept when that spelling appears on a fetched page.
        # The lookup's own extracted pairs are not what decides this.
        page_texts = []
        for src in sources.values():
            page_texts.append(src.get("validation_text") or src.get("text") or "")
            for page in src.get("pages") or []:
                page_texts.append(page.get("text") or "")
        haystack = "\n".join(page_texts)
        for kind in LISTS:
            items = raw.get(kind) if isinstance(raw, dict) else None
            for p in items or []:
                if not isinstance(p, dict):
                    continue
                s_name = str(p.get("source") or "").strip()
                t = str(p.get("translated") or "").strip()
                if not s_name or not t:
                    continue
                if not appears_in(s_name, haystack) or not appears_in(t, haystack):
                    continue
                pair = {"source": s_name, "translated": t}
                if pair not in doc["translations"][kind]:
                    doc["translations"][kind].append(pair)
    return doc
