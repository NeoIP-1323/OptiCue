"""Evidence-backed title knowledge. Legacy entries remain available for rechecking."""

from __future__ import annotations

import json
import re
import tempfile
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _key(value: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
    text = re.sub(r"[^\w\- ]+", "", text)
    return text.replace(" ", "_")[:80] or "untitled"


def _tight(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def _title_identity(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def _same_work(data: dict, title: str, series: str | None) -> bool:
    if series and data.get("series") and _title_identity(data["series"]) != _title_identity(series):
        return False
    # A series may include different films, reboots and characters with the same name.
    return bool(title) and _title_identity(data.get("title")) == _title_identity(title)


def _entity(data: dict) -> str:
    identity = data.get("source_identity") or {}
    if isinstance(identity, dict):
        return str(identity.get("entity_id") or identity.get("url") or data.get("source") or "")
    return ""


def _fresh(timestamp: str | None, max_age_days: int) -> bool:
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)
        return 0 <= age.days < max_age_days
    except (ValueError, TypeError, OverflowError):
        return False


def _revalidate_names(data, evidence):
    """Refresh old aliases only against newly attested pairs for this work and language.

    Never follow arbitrary saved URLs or promote historical sound-alikes. A
    fresh cast credit can corroborate a legacy spelling even if its URL moved.
    """
    source, target = evidence.get("source_language"), evidence.get("target_language")
    if not source or not target or not data.get("names"):
        return
    linked = {p.get("url") for p in evidence.get("related_sources") or [] if isinstance(p, dict)}
    linked.add(evidence.get("source"))
    forms = {}
    for pair in (evidence.get("translations") or {}).get("characters") or []:
        if not isinstance(pair, dict) or not pair.get("source") or not pair.get("translated"):
            continue
        url = pair.get("evidence_url")
        if url and url in linked:
            choices = forms.setdefault(_tight(pair["source"]), {})
            spelling = _tight(pair["translated"])
            # A linked spelling can contradict an old alias. Re-verification
            # additionally requires an independently linked reading.
            choices.setdefault(spelling, None)
            if pair.get("reading_url") and pair["reading_url"] in linked:
                choices[spelling] = pair
    count = 0
    for row in data["names"]:
        if not isinstance(row, dict) or row.get("target_language") != target:
            continue
        if row.get("source_language") not in (None, source) or not row.get("source"):
            continue
        if row.get("work_entity") and row["work_entity"] != _entity(evidence):
            continue
        choices = forms.get(_tight(row["source"]), {})
        if not choices:
            continue
        spelling = _tight(row.get("translated"))
        if len(choices) != 1 or spelling not in choices:
            row["status"] = "conflicting"
            continue
        pair = choices[spelling]
        if not pair:
            continue
        row.update(source_language=source, work_entity=_entity(evidence), kind="character name",
                   status="verified", verified_at=datetime.now(timezone.utc).isoformat(),
                   evidence_url=pair["evidence_url"])
        count += 1
    evidence.setdefault("research_metrics", {})["revalidated_names"] = count


class KnowledgeStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.title_dir = self.root / "titles"
        self.title_dir.mkdir(parents=True, exist_ok=True)

    def _read(self, path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def title_path(self, title: str, series: str | None = None) -> Path:
        # Different titles can share a legacy filename after punctuation removal
        # or truncation. Never borrow or overwrite that other title's data.
        key = _key(series or title)
        legacy = self.title_dir / (key + ".json")
        if legacy.exists() and _same_work(self._read(legacy), title, series):
            return legacy
        # Respect the previous title-only suffix when it belongs to this work.
        # Even that suffix can collide across similarly punctuated series.
        original = _title_identity(title)
        previous = self.title_dir / f"{key}-{uuid.uuid5(uuid.NAMESPACE_URL, original).hex}.json"
        if previous.exists() and _same_work(self._read(previous), title, series):
            return previous
        identity = json.dumps([original, _title_identity(series)])
        scoped = self.title_dir / f"{key}-{uuid.uuid5(uuid.NAMESPACE_URL, identity).hex}.json"
        if not legacy.exists() and not scoped.exists():
            return legacy
        return scoped

    def load_title(self, title: str, series: str | None = None) -> dict[str, Any]:
        data = self._read(self.title_path(title, series))
        if not _same_work(data, title, series) and series:
            data = self._read(self.title_path(title, None))
        if not _same_work(data, title, series):
            data = {}
        data.setdefault("names", [])
        data.setdefault("lore", "")
        data.setdefault("terms", [])
        return data

    @staticmethod
    def fresh_title(data: dict, max_age_days: int = 30) -> bool:
        """An unverified legacy document or a missing timestamp needs a new lookup."""
        return bool(_entity(data)) and _fresh(data.get("title_verified_at"), max_age_days)

    def save_title_lore(
        self,
        title: str,
        series: str | None,
        lore: str,
        terms: list[str],
        dropped_notes: list[str] | None = None,
        characters: list[str] | None = None,
        *,
        evidence: dict | None = None,
    ) -> None:
        if evidence and evidence.get("reused_saved_lore"):
            return  # Reading cached information must not renew its expiry date.
        path = self.title_path(title, series)
        data = self._read(path)
        if evidence and _entity(evidence) and evidence.get("status", "saved") == "saved":
            if not data and series:
                earlier = self.load_title(title)
                if _same_work(earlier, title, series):
                    data = earlier
            if _entity(data) and _entity(data) != _entity(evidence):
                # A work with the same display title resolved to a different entity.
                data = {}
            _revalidate_names(data, evidence)
            data.update(
                credits_version=2,
                source=evidence.get("source"),
                source_identity=evidence.get("source_identity") or {},
                related_sources=evidence.get("related_sources") or [],
                target_spellings=evidence.get("target_spellings") or [],
                source_language=evidence.get("source_language"),
                display_title=evidence.get("display_title") or evidence.get("title") or title,
                title_verified_at=datetime.now(timezone.utc).isoformat(),
                places=evidence.get("places") or [],
                character_genders=evidence.get("character_genders") or [],
                target_language=evidence.get("target_language"),
                translations=evidence.get("translations") or {},
            )
        else:
            data.pop("title_verified_at", None)
        data["lore"] = lore or ""
        data["terms"] = list(terms or [])
        data["dropped_notes"] = list(dropped_notes or [])
        data["characters"] = list(characters or [])
        data["title"] = title
        if series:
            data["series"] = series
        data.setdefault("names", [])
        self._write(path, data)

    def lookup_name(
        self, title: str, series: str | None, source_name: str, target_language: str
    ) -> dict[str, Any] | None:
        data = self.load_title(title, series)
        want = _tight(source_name)
        for item in data.get("names") or []:
            if not isinstance(item, dict) or item.get("target_language") != target_language:
                continue
            if _tight(item.get("source") or "") == want:
                return item
        return None

    def verified_names(
        self,
        title: str,
        series: str | None,
        source_language: str | None,
        target_language: str,
        max_age_days: int = 30,
    ) -> dict[str, dict]:
        """Freeze a per-job view of fresh, attested forms for this particular language pair."""
        if not source_language or not title or max_age_days <= 0:
            return {}
        data = self.find_saved_title(title, series)
        if not _same_work(data, title, series):
            return {}
        matches: dict[str, dict] = {}
        conflicts: set[str] = set()
        for item in data.get("names") or []:
            if not isinstance(item, dict) or item.get("source_language") != source_language:
                continue
            if item.get("target_language") != target_language or not item.get("translated"):
                continue
            if not item.get("evidence_url") or item.get("status") != "verified":
                continue
            if (item.get("work_entity") or "") != _entity(data):
                continue
            if not _fresh(item.get("verified_at"), max_age_days):
                continue
            key = _tight(item.get("source"))
            if key in matches and matches[key]["translated"] != item["translated"]:
                conflicts.add(key)
            if key:
                matches[key] = dict(item)
        return {key: item for key, item in matches.items() if key not in conflicts}

    def save_name(
        self,
        title: str,
        series: str | None,
        source_name: str,
        translated: str,
        target_language: str,
        evidence_url: str,
        *,
        source_language: str | None = None,
        kind: str = "",
    ) -> str:
        """Store a checked official name. If a later search disagrees, replace the stored entry."""
        if not (title and source_name and translated and evidence_url):
            return "skipped"
        path = self.title_path(title, series)
        data = self._read(path)
        names = list(data.get("names") or [])
        want = _tight(source_name)
        same = [
            item
            for item in names
            if isinstance(item, dict)
            and item.get("target_language") == target_language
            and item.get("source_language") in (None, source_language)
            and _tight(item.get("source")) == want
        ]
        action = "saved"
        if same:
            action = "unchanged" if _tight(same[0].get("translated")) == _tight(translated) else "replaced"
        data["names"] = [item for item in names if item not in same] + [
            {
                "source": source_name,
                "translated": translated,
                "kind": kind,
                "work_entity": _entity(data),
                "source_language": source_language,
                "target_language": target_language,
                "evidence_url": evidence_url,
                "status": "verified",
                "verified_at": datetime.now(timezone.utc).isoformat(),
            }
        ]
        data["title"] = title
        if series:
            data["series"] = series
        self._write(path, data)
        return action

    def find_saved_title(self, title: str, series: str | None = None) -> dict:
        """Prefer verified title evidence and abstain when an unspecified series is ambiguous."""
        direct = self.load_title(title, series)
        if series and direct.get("series") and _same_work(direct, title, series):
            return direct
        # A legacy title-only file can remain beside the more recent series
        # record. Never let directory order determine which cast to trust.
        records = []
        for path in self.title_dir.glob("*.json"):
            data = self._read(path)
            if _same_work(data, title, series):
                records.append(data)
        if not records:
            return direct
        if series:
            records = [r for r in records if r.get("series")] or records
        entities = {_entity(r) for r in records if _entity(r)}
        series_keys = {_title_identity(r["series"]) for r in records if r.get("series")}
        if len(entities) > 1 or len(series_keys) > 1:
            return {"names": [], "lore": "", "terms": []}
        chosen = max(records, key=lambda r: (
            self.fresh_title(r), bool(_entity(r)), str(r.get("title_verified_at") or ""), bool(r.get("series"))
        ))
        chosen.setdefault("names", [])
        chosen.setdefault("lore", "")
        chosen.setdefault("terms", [])
        return chosen
