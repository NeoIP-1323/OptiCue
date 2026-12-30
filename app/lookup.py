"""Wikipedia and Wikidata lookup. Only these lookups use the internet."""
from __future__ import annotations

import re
import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

import httpx

from . import cancellation
from .progress import note_retry
from .languages import wiki_lang
from .titles import normalize_title, title_key

# Wikidata properties that list names tied to a work.
P_CHARACTERS = "P674"      # characters
P_LOCATION = "P840"        # narrative location
P_MAIN_SUBJECT = "P921"    # main subject



_PLACE_OF = re.compile(
    r"\b(?:city|town|village|planet|kingdom|continent|island|country|region|capital) of "
    r"([A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]+){0,3})"
)
_NAMED = re.compile(r'\b(?:named|called)\s+"([^"\n]{2,40})"')
_QUOTED = re.compile(r'"([^"\n]{2,40})"')
_ALLCAPS = re.compile(r"\b[A-Z]{3,}(?:\s+[A-Z]{2,})*\b")
_STOP = {
    "the", "a", "an", "and", "or", "of", "in", "on", "during", "early", "meanwhile",
    "significant", "setting", "plot", "synopsis", "gameplay", "planet",
}


def _setting_section(text: str) -> str:
    m = re.search(r"Setting and characters\s*=*\s*(.*?)(?:\n=+\s*Plot\s*=+|\n==\s)", text, re.S | re.I)
    if m and m.group(1).strip():
        return m.group(1)
    return text[:6000]


def _add_unique(items: list[str], value: str) -> None:
    value = re.sub(r"\s+", " ", value).strip(" .,;:\"'")
    if not value or value.casefold() in _STOP or len(value) < 3:
        return
    if any(value.casefold() == x.casefold() or value.casefold() == split_base(x) for x in items):
        return
    items.append(value)


def split_base(entry: str) -> str:
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", entry.strip())
    return (m.group(1) if m else entry).strip().casefold()


_GROUP_HEADING = re.compile(
    r"characters|department|monsters|survivors|cast|notes|references|police|production|episodes",
    re.I,
)
_HEADING = re.compile(r"^(={2,5})\s*(.+?)\s*\1\s*$", re.M)
_JP = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")


def extract_list_characters(text: str) -> list[str]:
    """Character names from a 'List of ... characters' article, with a Japanese form when the page gives one."""
    found: list[str] = []
    matches = list(_HEADING.finditer(text))
    for i, m in enumerate(matches):
        level = len(m.group(1))
        name = m.group(2).strip().strip('"')
        if level < 3 or _GROUP_HEADING.search(name):
            continue
        if name.casefold() in {"notes", "references"}:
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end]
        jp = None
        paren = re.search(r"\(([^)]{1,80})\)", body[:240])
        if paren and _JP.search(paren.group(1)):
            jp = paren.group(1).split(",")[0].strip()
        parts = [p.strip() for p in re.split(r"\s+and\s+", name) if p.strip()]
        for part in parts:
            entry = f"{part} ({jp})" if jp and len(parts) == 1 else part
            _add_unique(found, entry)
    return found


def extract_places_and_terms(text: str, characters: list[str]) -> tuple[list[str], list[str]]:
    """Short place and term lists taken from the source text, for the support document."""
    section = _setting_section(text)
    places: list[str] = []
    terms: list[str] = []
    for name in _PLACE_OF.findall(section):
        _add_unique(places, name)
    for name in _NAMED.findall(section):
        _add_unique(places, name)
    char_bases = {split_base(c) for c in characters}
    for c in characters:
        for part in re.split(r"[\s()]+", c):
            if len(part) >= 3:
                char_bases.add(part.casefold())
    for name in _QUOTED.findall(section):
        if name.casefold() in {p.casefold() for p in places}:
            continue
        _add_unique(terms, name)
    for name in _ALLCAPS.findall(section):
        if name.casefold() in char_bases:
            continue
        if re.fullmatch(r"[IVXLCDM]+", name):
            continue
        _add_unique(terms, name)
    return places[:12], terms[:20]


class LookupError(RuntimeError):
    pass


class AmbiguousPage(LookupError):
    pass


class Lookup(Protocol):
    def search(self, title: str, content_type: str | None = None) -> list[dict[str, Any]]: ...

    def fetch(self, ref: str, target_language: str | None = None) -> dict[str, Any]: ...


def _clean_snippet(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html or "").strip()


def _query_language(text: str) -> str:
    """Use the script of the query before trying the English catalog."""
    for pattern, language in ((r"[\u3040-\u30ff]", "ja"), (r"[\uac00-\ud7af]", "ko"),
                              (r"[\u3400-\u9fff]", "zh"), (r"[\u0400-\u04ff]", "ru"),
                              (r"[\u0600-\u06ff]", "ar")):
        if re.search(pattern, text):
            return language
    return "en"


def _retry_delay(value: str | None) -> float:
    if not value:
        return 0.5
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0.5


class _JobCache:
    """Only successful responses and parsed pages survive between stages of a single job."""

    def __init__(self):
        self.responses = OrderedDict()
        self.collector = None


class _RequestBudget:
    """One bounded HTTP budget for a whole stage, including nested enrichment."""

    def __init__(self, metrics, max_requests, seconds, cache, source_language):
        self.metrics = metrics
        metrics.update(http_requests=0, http_retries=0, http_cache_hits=0, http_errors=0, http_seconds=0.0)
        self.max_requests = max_requests
        self.seconds = seconds
        self.cache = cache
        self.source_language = source_language

    def reserve(self, timeout):
        left = self.seconds - self.metrics["http_seconds"]
        if self.metrics["http_requests"] >= self.max_requests or left <= 0:
            self.metrics["http_limit"] = "requests" if left > 0 else "time"
            raise LookupError("research HTTP budget reached")
        self.metrics["http_requests"] += 1
        return min(timeout, left)


class WikipediaLookup:
    def __init__(self, timeout: float = 20.0, user_agent: str = "OptiCue/1.0 (https://en.wikipedia.org/wiki/Special:ApiFeatureUsage; student project)"):
        self.timeout = timeout
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._budget = ContextVar("research_http", default=None)
        self._job_cache = ContextVar("research_job_cache", default=None)
        self._cooldowns: dict[str, float] = {}

    @contextmanager
    def research_job(self):
        """Share results between title and name lookup, then release the job's cached data."""
        token = self._job_cache.set(_JobCache())
        try:
            yield
        finally:
            self._job_cache.reset(token)

    @contextmanager
    def research_session(self, metrics: dict, *, max_requests: int = 64, seconds: float = 180.0,
                         source_language: str | None = None):
        """Keep cached dialogue-related queries isolated between jobs."""
        cache = self._job_cache.get() or _JobCache()
        token = self._budget.set(_RequestBudget(metrics, max_requests, seconds, cache, source_language))
        try:
            yield metrics
        finally:
            self._budget.reset(token)

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        budget = self._budget.get()
        key = (url, tuple(sorted((k, str(v)) for k, v in params.items())))
        if budget and key in budget.cache.responses:
            budget.metrics["http_cache_hits"] += 1
            budget.cache.responses.move_to_end(key)
            return budget.cache.responses[key]
        host = urlsplit(url).hostname
        if self._cooldowns.get(host, 0) > time.monotonic():
            if budget:
                budget.metrics["http_cooldown"] = True
            raise LookupError("lookup provider cooling down")
        for attempt in range(2):
            timeout = budget.reserve(self.timeout) if budget else self.timeout
            if attempt and budget:
                note_retry()
                budget.metrics["http_retries"] += 1
            started = time.monotonic()
            try:
                r = cancellation.request("GET", url, params=params, headers=self.headers,
                                         timeout=timeout, follow_redirects=True)
            except httpx.HTTPError as exc:
                # Avoid retrying every entity when the provider is unavailable.
                self._cooldowns[host] = time.monotonic() + self.timeout
                if budget:
                    budget.metrics["http_errors"] += 1
                raise LookupError(f"lookup failed: {type(exc).__name__}") from exc
            finally:
                if budget:
                    budget.metrics["http_seconds"] += time.monotonic() - started
            if r.status_code == 200:
                try:
                    result = r.json()
                except ValueError:
                    result = None
                if isinstance(result, dict) and not result.get("error"):
                    if budget:
                        budget.cache.responses[key] = result
                        if len(budget.cache.responses) > 96:
                            budget.cache.responses.popitem(last=False)
                    return result
            if budget:
                budget.metrics["http_errors"] += 1
            if r.status_code not in {429, 502, 503, 504}:
                raise LookupError(f"lookup returned {r.status_code} or invalid provider response")
            delay = _retry_delay(r.headers.get("Retry-After"))
            if attempt or delay > 2 or (budget and delay + budget.metrics["http_seconds"] >= budget.seconds):
                self._cooldowns[host] = time.monotonic() + max(delay, self.timeout)
                if budget:
                    budget.metrics["http_cooldown"] = True
                raise LookupError(f"lookup returned {r.status_code}, provider cooling down")
            cancellation.sleep(delay)
            if budget:
                budget.metrics["http_seconds"] += delay

    def search(self, title, content_type=None):
        title = normalize_title(title) or title
        results: dict[str, dict] = {}
        matched_entities = {}
        wanted = title_key(title)
        for lang in dict.fromkeys((_query_language(title), "en")):
            host = f"https://{lang}.wikipedia.org"
            query = f"{title} {content_type}" if content_type and lang == "en" else title
            data = self._get(host + "/w/api.php", {
                "action": "query", "list": "search", "srsearch": query, "srlimit": 5,
                "format": "json", "utf8": 1,
            })
            for item in (data.get("query") or {}).get("search") or []:
                if not isinstance(item, dict) or not isinstance(item.get("title"), str):
                    continue
                t = item["title"]
                url = host + "/wiki/" + quote(t.replace(" ", "_"))
                ref = "wiki:" + t if lang == "en" else url
                results[ref] = {
                    "id": ref, "title": t, "language": lang, "url": url,
                    "description": _clean_snippet(item.get("snippet", "")),
                }
            try:
                wd = self._get("https://www.wikidata.org/w/api.php", {
                    "action": "wbsearchentities", "search": title, "language": lang,
                    "uselang": lang, "limit": 5, "format": "json",
                })
            except LookupError:
                if not results:
                    raise
                wd = {}
            for item in wd.get("search") or []:
                if not isinstance(item, dict) or not re.fullmatch(r"Q\d+", str(item.get("id") or "")):
                    continue
                ref = "wikidata:" + item["id"]
                forms = [item.get("label"), (item.get("match") or {}).get("text"), *(item.get("aliases") or [])]
                aliases = [form for form in forms if isinstance(form, str) and title_key(form) == wanted]
                if aliases:
                    matched_entities[item["id"]] = item
                results.setdefault(ref, {
                    "id": ref, "entity_id": item["id"], "aliases": aliases,
                    "title": item.get("label") or item["id"],
                    "description": item.get("description", ""),
                    "url": "https://www.wikidata.org/wiki/" + item["id"],
                })
            if matched_entities or any(title_key(r["title"]) == wanted for r in results.values()):
                break
        ranked = sorted(results.values(), key=lambda r: title_key(r["title"]) != wanted)
        return self._add_series_candidates(title, ranked, list(matched_entities.values()))

    def _wiki_exists(self, page_title: str) -> bool:
        data = self._get("https://en.wikipedia.org/w/api.php", {
            "action": "query", "titles": page_title, "format": "json",
        })
        pages = (data.get("query") or {}).get("pages") or {}
        page = next(iter(pages.values()), {})
        return bool(page) and "missing" not in page

    def _series_from_wikidata(self, hits: list[dict], results) -> tuple[str | None, str | None]:
        """Return (series name, series qid) when the title is a film or episode of a series."""
        # Never attach a series to a title solely on the first fuzzy text hit.
        if len(hits) != 1:
            return None, None
        for item in hits:
            qid = item.get("id")
            if not qid:
                continue
            try:
                ent = self._entity(qid)
            except LookupError:
                continue
            # Collapse only links the entity explicitly attests, never two
            # same-title works in the provider's results.
            links = ent.get("sitelinks") or {}
            for candidate in results:
                site = str(candidate.get("language") or "") + "wiki"
                if (links.get(site) or {}).get("title") == candidate.get("title"):
                    candidate["entity_id"] = qid
            claims = ent.get("claims") or {}
            desc = ((ent.get("descriptions") or {}).get("en") or {}).get("value", "").casefold()
            label = ((ent.get("labels") or {}).get("en") or {}).get("value") or item.get("label") or ""
            # P179 series membership, then P144 underlying work.
            based = []
            for claim in claims.get("P179", []) + claims.get("P144", []):
                val = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(val, dict) and val.get("id"):
                    based.append(val["id"])
            if based and any(word in desc for word in ("film", "movie", "episode", "special", "ova")):
                try:
                    labels = self._labels(based[:1], ["en"]).get(based[0]) or {}
                except LookupError:
                    continue
                series = (labels.get("labels") or {}).get("en")
                if series:
                    return series, based[0]
            if "television series" in desc or desc.endswith("series"):
                return label, qid
        return None, None

    def _add_series_candidates(self, title: str, results: list[dict[str, Any]], hits: list[dict]) -> list[dict[str, Any]]:
        """Identify the series a title comes from and add that series and its character list."""
        series, _qid = self._series_from_wikidata(hits, results)
        if not series:
            for item in results:
                m = re.match(r"List of (.+) characters$", item.get("title") or "", re.I)
                if m and title_key(m.group(1)) == title_key(title):
                    series = m.group(1).strip()
                    break
        if not series:
            return results
        extra: list[dict[str, Any]] = []
        known = {str(r.get("title") or "").casefold() for r in results}
        list_title = f"List of {series} characters"
        try:
            if list_title.casefold() not in known and self._wiki_exists(list_title):
                extra.append({
                    "id": "wiki:" + list_title,
                    "title": list_title,
                    "description": f"Character list for the series {series}.",
                    "url": "https://en.wikipedia.org/wiki/" + quote(list_title.replace(" ", "_")),
                    "series": series,
                    "role": "character_list",
                })
        except LookupError:
            pass
        if series.casefold() not in known:
            extra.append({
                "id": "wiki:" + series,
                "title": series,
                "description": f"Series this title comes from: {series}.",
                "url": "https://en.wikipedia.org/wiki/" + quote(series.replace(" ", "_")),
                "series": series,
                "role": "series",
                "entity_id": _qid,
            })
        for item in results:
            if title_key(item.get("title") or "") == title_key(title) or item.get("aliases"):
                item.setdefault("series", series)
            if (item.get("title") or "").casefold() == list_title.casefold():
                item["role"] = "character_list"
                item["series"] = series
            elif (item.get("title") or "").casefold() == series.casefold():
                if _qid and item.get("entity_id") and item["entity_id"] != _qid:
                    continue
                item["role"] = "series"
                item["series"] = series
                if _qid:
                    item["entity_id"] = _qid
        # Prefer the work itself to its supporting pages.
        ranked = results + extra
        ranked.sort(key=lambda r: 0 if title_key(r["title"]) == title_key(title)
                    else 1 if r.get("role") == "series" else 2 if r.get("role") == "character_list" else 3)
        return ranked

    def _labels(self, ids: list[str], langs: list[str]) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for i in range(0, len(ids), 50):
            batch = ids[i:i + 50]
            data = self._get("https://www.wikidata.org/w/api.php", {
                "action": "wbgetentities", "ids": "|".join(batch), "props": "labels|aliases",
                "languages": "|".join(langs), "format": "json",
            })
            for qid, ent in (data.get("entities") or {}).items():
                labels = {lang: v.get("value", "") for lang, v in (ent.get("labels") or {}).items()}
                aliases = {
                    lang: [a.get("value", "") for a in vals]
                    for lang, vals in (ent.get("aliases") or {}).items()
                }
                out[qid] = {"labels": labels, "aliases": aliases}  # type: ignore[assignment]
        return out

    def _entity(self, qid: str) -> dict[str, Any]:
        data = self._get("https://www.wikidata.org/w/api.php", {
            "action": "wbgetentities", "ids": qid, "props": "claims|labels|sitelinks|descriptions",
            "languages": "en", "format": "json",
        })
        return (data.get("entities") or {}).get(qid) or {}


    def _translate_extracted(self, groups, translations, work_title: str, tl: str) -> None:
        """Add a translated form only when Wikidata has that label for this work."""
        title_words = [w for w in re.findall(r"[A-Za-z0-9]+", work_title) if len(w) > 2]
        for kind in ("places", "terms"):
            have = {p.get("source", "").casefold() for p in translations.get(kind, [])}
            for entry in groups[kind]:
                base = entry.split(" (")[0].strip()
                if base.casefold() in have:
                    continue
                try:
                    found = self._get("https://www.wikidata.org/w/api.php", {
                        "action": "wbsearchentities", "search": base, "language": "en",
                        "uselang": "en", "limit": 5, "format": "json",
                    })
                except LookupError:
                    continue
                match_id = None
                for item in found.get("search", []):
                    label = (item.get("label") or "")
                    desc = (item.get("description") or "")
                    if label.casefold() != base.casefold():
                        continue
                    blob = (label + " " + desc).casefold()
                    if title_words and not any(w.casefold() in blob for w in title_words):
                        continue
                    match_id = item.get("id")
                    break
                if not match_id:
                    continue
                labels = self._labels([match_id], ["en", tl]).get(match_id) or {}
                tr = (labels.get("labels") or {}).get(tl)
                if tr and tr.casefold() != base.casefold():
                    translations.setdefault(kind, []).append({"source": base, "translated": tr})
                    have.add(base.casefold())

    def _series_title_of_list(self, page_title: str | None) -> str | None:
        m = re.match(r"List of (.+) characters$", page_title or "", re.I)
        return m.group(1).strip() if m else None

    def _page_extract(self, page_title: str) -> str:
        data = self._get("https://en.wikipedia.org/w/api.php", {
            "action": "query", "prop": "extracts", "explaintext": 1,
            "redirects": 1, "titles": page_title, "format": "json",
        })
        pages = (data.get("query") or {}).get("pages") or {}
        page = next(iter(pages.values()), {})
        if "missing" in page:
            return ""
        return page.get("extract", "") or ""

    def fetch(self, ref, target_language=None):
        ref = ref.strip()
        qid = None
        page_title = None
        language = "en"
        revision = None
        text_parts: list[str] = []
        url = ref
        if ref.startswith("wikidata:") or re.fullmatch(r"Q\d+", ref) or "wikidata.org/wiki/" in ref:
            qid = ref.split("wikidata:")[-1].split("/")[-1]
        else:
            page_title = ref
            if page_title.startswith("wiki:"):
                page_title = page_title[5:]
            m = re.match(r"https?://([a-z-]+)\.wikipedia\.org/wiki/([^#?]+)", page_title)
            if m:
                from urllib.parse import unquote
                language = m.group(1)
                page_title = unquote(m.group(2)).replace("_", " ")
            host = f"https://{language}.wikipedia.org"
            data = self._get(host + "/w/api.php", {
                "action": "query", "prop": "extracts|pageprops|info", "explaintext": 1,
                "redirects": 1, "titles": page_title, "format": "json",
            })
            pages = (data.get("query") or {}).get("pages") or {}
            page = next(iter(pages.values()), {})
            if "missing" in page or not page:
                raise LookupError(f"page not found: {page_title}")
            if "disambiguation" in (page.get("pageprops") or {}):
                raise AmbiguousPage("ambiguous work page")
            page_title = page.get("title", page_title)
            revision = page.get("lastrevid")
            text_parts.append(page.get("extract", ""))
            qid = (page.get("pageprops") or {}).get("wikibase_item")
            url = host + "/wiki/" + quote(page_title.replace(" ", "_"))

        groups: dict[str, list[str]] = {"characters": [], "places": [], "terms": []}
        title = page_title
        if qid:
            try:
                ent = self._entity(qid)
            except LookupError:
                if not any(text_parts):
                    raise
                ent = {}
            title = title or ((ent.get("labels") or {}).get("en") or {}).get("value") or qid
            if not page_title:
                url = "https://www.wikidata.org/wiki/" + qid
                from .research_pages import site_lang
                budget = self._budget.get()
                original = site_lang(budget.source_language) if budget else None
                # A valid entity may have no English article. Only follow an
                # explicit sitelink and reject redirects to a different item.
                for lang in dict.fromkeys((original, "en", site_lang(target_language))):
                    if not lang or not re.fullmatch("[a-z]{2,3}", lang):
                        continue
                    site = ((ent.get("sitelinks") or {}).get(lang + "wiki") or {}).get("title")
                    if not site:
                        continue
                    host = f"https://{lang}.wikipedia.org"
                    data = self._get(host + "/w/api.php", {
                        "action": "query", "prop": "extracts|pageprops|info", "explaintext": 1,
                        "redirects": 1, "titles": site, "format": "json",
                    })
                    pages = (data.get("query") or {}).get("pages") or {}
                    page = next(iter(pages.values()), {})
                    props = page.get("pageprops") or {}
                    if not page.get("extract") or "disambiguation" in props:
                        continue
                    if props.get("wikibase_item") and props["wikibase_item"] != qid:
                        continue
                    if not props.get("wikibase_item") and title_key(page.get("title") or site) != title_key(site):
                        continue
                    title = page.get("title") or site
                    language = lang
                    url = host + "/wiki/" + quote(title.replace(" ", "_"))
                    revision = page.get("lastrevid")
                    text_parts.append(page["extract"])
                    break
            claims = ent.get("claims") or {}
            prop_kind = {P_CHARACTERS: "characters", P_LOCATION: "places", P_MAIN_SUBJECT: "terms"}
            ids_by_kind: dict[str, list[str]] = {"characters": [], "places": [], "terms": []}
            for prop, kind in prop_kind.items():
                for claim in claims.get(prop, []):
                    val = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                    if isinstance(val, dict) and val.get("id"):
                        ids_by_kind[kind].append(val["id"])
            all_ids = [q for ids in ids_by_kind.values() for q in ids]
            langs = ["en"]
            tl = wiki_lang(target_language) if target_language and target_language != "none" else None
            if tl and tl != "en":
                langs.append(tl)
            try:
                labels = self._labels(list(dict.fromkeys(all_ids)), langs) if all_ids else {}
            except LookupError:
                labels = {}
            translations: dict[str, list[dict[str, str]]] = {"characters": [], "places": [], "terms": []}
            for kind, ids in ids_by_kind.items():
                for q in ids:
                    info = labels.get(q) or {}
                    en = (info.get("labels") or {}).get("en")
                    if not en:
                        continue
                    alias = None
                    for a in (info.get("aliases") or {}).get("en", []):
                        if a and a.casefold() != en.casefold():
                            alias = a
                            break
                    groups[kind].append(f"{en} ({alias})" if alias else en)
                    if tl:
                        tr = (info.get("labels") or {}).get(tl)
                        if tr:
                            translations[kind].append({"source": en, "translated": tr})
            for kind, entries in groups.items():
                if entries:
                    text_parts.append(kind.capitalize() + ": " + "; ".join(entries))
            if tl:
                # Translated labels are part of what the lookup returned.
                for kind, pairs in translations.items():
                    for p in pairs:
                        text_parts.append(p["translated"])
        else:
            translations = {"characters": [], "places": [], "terms": []}

        article = "\n".join(p for p in text_parts if p)
        if page_title and re.match(r"List of .+ characters$", page_title, re.I):
            for entry in extract_list_characters(article):
                if not any(split_base(entry) == split_base(x) for x in groups["characters"]):
                    groups["characters"].append(entry)
        # English capitalization heuristics on other scripts tend to extract
        # production-company credits. Keep Wikidata labels for these pages and
        # let the source-language writer extract names from linked editions.
        english_text = article if language == "en" else ""
        extra_places, extra_terms = extract_places_and_terms(english_text, groups["characters"])
        from .background_facts import extract_lore_terms
        for name in extract_lore_terms(english_text, groups["characters"]):
            if not any(split_base(name) == split_base(x) or split_base(name).rstrip("s") == split_base(x).rstrip("s") for x in extra_terms):
                extra_terms.append(name)
        for name in extra_places:
            if not any(split_base(name) == split_base(x) for x in groups["places"]):
                groups["places"].append(name)
        for name in extra_terms:
            if not any(split_base(name) == split_base(x) for x in groups["terms"]):
                groups["terms"].append(name)
        tl = wiki_lang(target_language) if target_language and target_language != "none" else None
        # A background job has a separate batched name pass. Do not consume
        # the page budget by searching the entire roster and every lore term.
        if tl and tl != "en" and language == "en" and self._budget.get() is None:
            self._translate_extracted(groups, translations, title or "", tl)

        lists = []
        for kind, entries in groups.items():
            if entries:
                lists.append(kind.capitalize() + ": " + "; ".join(entries))
        # Put the name lists before the article so a length cap cannot drop Wikidata names.
        validation_text = "\n".join(lists + [article])
        text = validation_text if len(validation_text) <= 12000 else validation_text[:12000]
        result = {
            "id": ref,
            "title": title,
            "url": url,
            "language": language,
            "entity_id": qid,
            "revision": revision,
            "text": text,
            "validation_text": validation_text,
            "characters": groups["characters"],
            "places": groups["places"],
            "terms": groups["terms"],
            "translations": translations if (target_language and target_language != "none") else {},
        }
        # The enrichment heuristics use English headings and names. Localized
        # pages are read directly through their Wikidata/language links.
        if language != "en":
            return result
        return self._enrich_background(result, page_title or title, article, target_language)

    def collect_research_pages(self, ref, uploaded_title=None, video_language=None, target_language=None):
        """Chosen page, its video-language and translation-language versions, and the uploaded title's own pages."""
        from .research_pages import PageCollector
        budget = self._budget.get()
        collector = budget.cache.collector if budget else None
        if collector is None:
            collector = PageCollector(self)
            if budget:
                budget.cache.collector = collector
        return collector.collect(ref, None, uploaded_title, video_language, target_language)

    def _enrich_background(self, result, page_title, article, target_language):
        """Add series lore, gender, and target-language forms to a fetched source.

        A character list does not hold every series term, so the series page is read too
        when the list title names the series. Gender and translated forms are kept only
        when a source states them.
        """
        from .background_facts import (
            character_genders,
            extract_lore_terms,
            target_language_texts,
            translated_forms,
        )
        related = []
        texts = [article or "", result.get("validation_text") or ""]
        series = self._series_title_of_list(page_title)
        if series:
            try:
                series_text = self._page_extract(series)
            except LookupError:
                series_text = ""
            if series_text:
                related.append({"title": series, "role": "series", "url": "https://en.wikipedia.org/wiki/" + quote(series.replace(" ", "_"))})
                texts.append(series_text)
                places, terms = extract_places_and_terms(series_text, result["characters"])
                for name in places:
                    if not any(split_base(name) == split_base(x) for x in result["places"]):
                        result["places"].append(name)
                for name in terms + extract_lore_terms(series_text, result["characters"]):
                    if not any(
                        split_base(name) == split_base(x)
                        or split_base(name).rstrip("s").casefold() == split_base(x).rstrip("s").casefold()
                        for x in result["terms"]
                    ):
                        result["terms"].append(name)
                # Prefer a term that carries its original-language form.
                merged = []
                for term in sorted(result["terms"], key=lambda t: 0 if "(" in t else 1):
                    base = split_base(term).casefold().rstrip("s")
                    hit = next((i for i, t in enumerate(merged) if split_base(t).casefold().rstrip("s") == base), None)
                    if hit is None:
                        merged.append(term)
                    elif "(" in term and "(" not in merged[hit]:
                        merged[hit] = term
                result["terms"] = merged
        from .background_facts import drop_unrelated_terms
        kept_terms, dropped_terms = drop_unrelated_terms(result["terms"], texts)
        result["terms"] = kept_terms
        if dropped_terms:
            result["dropped_terms"] = dropped_terms
            translations = result.get("translations") or {}
            if translations.get("terms"):
                dropped_bases = {split_base(str(t)) for t in dropped_terms}
                translations["terms"] = [
                    pair for pair in translations["terms"]
                    if split_base(str(pair.get("source") or "")) not in dropped_bases
                ]
        result["related_sources"] = related
        result["character_genders"] = character_genders(
            result["characters"], texts, self, series or page_title, use_wikidata=self._budget.get() is None,
        )
        tl = wiki_lang(target_language) if target_language and target_language != "none" else None
        if tl and tl != "en":
            pages = [page_title] + [r["title"] for r in related]
            target_pages = target_language_texts(self, pages, tl)
            found = translated_forms([t["text"] for t in target_pages], {
                "characters": result["characters"],
                "places": result["places"],
                "terms": result["terms"],
            })
            translations = result.get("translations") or {"characters": [], "places": [], "terms": []}
            for kind in ("characters", "places", "terms"):
                have = {str(p.get("source", "")).casefold() for p in translations.get(kind) or []}
                for pair in found.get(kind) or []:
                    if pair["source"].casefold() not in have:
                        translations.setdefault(kind, []).append(pair)
                        have.add(pair["source"].casefold())
            result["translations"] = translations
            result["target_language_sources"] = [{"title": t["title"], "url": t["url"]} for t in target_pages]
            extra = []
            for kind, pairs in translations.items():
                for pair in pairs:
                    extra.append(pair["translated"])
            if extra:
                result["validation_text"] = (result.get("validation_text") or "") + "\n" + "\n".join(extra)
        # Keep the original-language term forms visible to validation.
        if result["terms"]:
            result["validation_text"] = (result.get("validation_text") or "") + "\nTerms: " + "; ".join(result["terms"])
        return result
