
"""Pages the research agent reads: the chosen page, its video-language and translation-language versions,
and the uploaded title's own pages, found through Wikidata sitelinks and Wikipedia language links.

The text keeps headings, lists, and table rows. Nothing here decides which names are saved.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, unquote

from .languages import normalize_spoken, wiki_lang
from .titles import title_key

_TRAIL = re.compile(
    r"^(references|notes|footnotes|sources|citations|external links|further reading|bibliography|"
    r"see also|脚注|注釈|出典|参考文献|外部リンク|関連項目|参考资料|參考資料|外部链接|外部連結|"
    r"参见|參見|注释|註釋|註脚|注解)$",
    re.I,
)
_HEADING = re.compile(r"^(={2,5})\s*(.+?)\s*\1\s*$")


def site_lang(code: str | None) -> str | None:
    """Wikipedia site language for a language code, e.g. zh-Hant -> zh."""
    if not code or code == "none":
        return None
    c = normalize_spoken(code) or code
    c = str(c).lower()
    if c.startswith("zh") or c == "yue":
        return "zh"
    return c.split("-")[0]


def detect_video_language(spoken: str | None, transcript: str) -> str | None:
    """Spoken language code, or a script-based guess when the speech model did not report one."""
    if spoken:
        code = normalize_spoken(spoken)
        if code:
            return code
    text = transcript or ""
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    return None


def _norm_title(value: str) -> str:
    return title_key(unquote(str(value or "")))


def drop_trailing_sections(text: str) -> str:
    out = []
    skipping_level = None
    for line in (text or "").splitlines():
        m = _HEADING.match(line.strip())
        if m:
            level = len(m.group(1))
            if skipping_level is not None and level <= skipping_level:
                skipping_level = None
            if skipping_level is None and _TRAIL.match(m.group(2).strip()):
                skipping_level = level
                continue
        if skipping_level is None:
            out.append(line.rstrip())
    cleaned = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


class PageCollector:
    def __init__(self, lookup):
        self.lookup = lookup
        self.cache: dict[tuple, dict | None] = {}

    def _get(self, url, params):
        return self.lookup._get(url, params)

    def page_text(self, lang: str, title: str, variant: str | None = None) -> dict[str, Any] | None:
        key = (lang, title, variant)
        if key in self.cache:
            return self.cache[key]
        host = f"https://{lang}.wikipedia.org"
        result = None
        # Rendered HTML keeps table rows; plain extracts drop many tables.
        params = {"action": "parse", "page": title, "prop": "text|revid", "redirects": 1,
                  "format": "json", "disableeditsection": 1}
        if variant and lang == "zh":
            params["variant"] = variant
        try:
            data = self._get(host + "/w/api.php", params)
            parsed = data.get("parse") or {}
            html = ((parsed.get("text") or {}).get("*")) or ""
            text = html_to_text(html) if html else ""
            if text:
                real = parsed.get("title") or title
                result = {"title": real, "language": lang, "url": host + "/wiki/" + quote(real.replace(" ", "_")),
                          "text": text, "revision": parsed.get("revid")}
        except Exception:
            result = None
        if result is None:
            params = {"action": "query", "prop": "extracts|info", "explaintext": 1, "redirects": 1,
                      "titles": title, "format": "json"}
            if variant and lang == "zh":
                params["variant"] = variant
            try:
                data = self._get(host + "/w/api.php", params)
                page = next(iter(((data.get("query") or {}).get("pages") or {}).values()), {})
                text = page.get("extract") or ""
                if text:
                    real = page.get("title", title)
                    result = {"title": real, "language": lang, "url": host + "/wiki/" + quote(real.replace(" ", "_")),
                              "text": drop_trailing_sections(text), "revision": page.get("lastrevid")}
            except Exception:
                result = None
        if result is not None:
            self.cache[key] = result
            if len(self.cache) > 40:
                self.cache.pop(next(iter(self.cache)))
        return result

    def qid_for_enwiki(self, title: str) -> str | None:
        try:
            data = self._get("https://en.wikipedia.org/w/api.php", {
                "action": "query", "prop": "pageprops", "ppprop": "wikibase_item",
                "redirects": 1, "titles": title, "format": "json"})
        except Exception:
            return None
        page = next(iter(((data.get("query") or {}).get("pages") or {}).values()), {})
        return (page.get("pageprops") or {}).get("wikibase_item")

    def sitelinks(self, qid: str) -> dict[str, str]:
        try:
            data = self._get("https://www.wikidata.org/w/api.php", {
                "action": "wbgetentities", "ids": qid, "props": "sitelinks", "format": "json"})
        except Exception:
            return {}
        ent = (data.get("entities") or {}).get(qid) or {}
        out = {}
        for site, link in (ent.get("sitelinks") or {}).items():
            if site.endswith("wiki") and link.get("title"):
                out[site[:-4]] = link["title"]
        return out

    def langlinks(self, lang: str, title: str) -> dict[str, str]:
        try:
            data = self._get(f"https://{lang}.wikipedia.org/w/api.php", {
                "action": "query", "prop": "langlinks", "lllimit": 500, "redirects": 1,
                "titles": title, "format": "json"})
        except Exception:
            return {}
        page = next(iter(((data.get("query") or {}).get("pages") or {}).values()), {})
        return {l["lang"]: l["*"] for l in page.get("langlinks") or [] if l.get("lang") and l.get("*")}

    def title_item(self, uploaded_title: str) -> str | None:
        """Wikidata item of the uploaded title itself."""
        want = _norm_title(uploaded_title)
        if not want:
            return None
        from .lookup import _query_language
        for lang in dict.fromkeys((_query_language(uploaded_title), "en")):
            try:
                data = self._get("https://www.wikidata.org/w/api.php", {
                    "action": "wbsearchentities", "search": uploaded_title, "language": lang,
                    "uselang": lang, "limit": 5, "format": "json"})
            except Exception:
                continue
            hits = set()
            for item in data.get("search", []):
                names = [item.get("label") or ""] + list(item.get("aliases") or [])
                if item.get("match", {}).get("text"):
                    names.append(item["match"]["text"])
                if any(_norm_title(n) == want for n in names if n):
                    hits.add(item.get("id"))
            if hits:
                return next(iter(hits)) if len(hits) == 1 else None
        return None

    def versions(self, links: dict[str, str], wanted: list[str], variant: str | None, role: str) -> list[dict[str, Any]]:
        pages = []
        for lang in wanted:
            title = links.get(lang)
            if not title:
                continue
            page = self.page_text(lang, title, variant if lang == "zh" else None)
            if page:
                pages.append({**page, "role": role})
        return pages

    def collect(self, ref: str, chosen_title: str | None, uploaded_title: str | None,
                video_language: str | None, target_language: str | None) -> list[dict[str, Any]]:
        variant = None
        if target_language:
            wl = wiki_lang(target_language)
            if wl in {"zh-hant", "zh-hans", "zh-hk", "zh-tw"}:
                variant = wl
        wanted: list[str] = []
        for lang in (site_lang(video_language), site_lang(target_language), "en"):
            if lang and re.fullmatch("[a-z]{2,3}", lang) and lang not in wanted:
                wanted.append(lang)

        pages: list[dict[str, Any]] = []
        ref = (ref or "").strip()
        qid = None
        page_lang = "en"
        page_title = chosen_title
        if ref.startswith("wikidata:") or re.fullmatch(r"Q\d+", ref) or "wikidata.org/wiki/" in ref:
            qid = ref.split("wikidata:")[-1].split("/")[-1]
            page_title = None
        else:
            t = ref[5:] if ref.startswith("wiki:") else ref
            m = re.search(r"([a-z\-]+)\.wikipedia\.org/wiki/([^#?]+)", t)
            if m:
                page_lang = m.group(1)
                t = unquote(m.group(2)).replace("_", " ")
            page_title = t or chosen_title
            if page_title:
                if page_lang == "en":
                    qid = self.qid_for_enwiki(page_title)
                else:
                    qid = None

        links: dict[str, str] = {}
        if qid:
            links = self.sitelinks(qid)
        if page_title:
            links.setdefault(page_lang, page_title)
            if page_lang not in wanted:
                wanted.append(page_lang)
            if any(lang not in links for lang in wanted):
                for lang, title in self.langlinks(page_lang, page_title).items():
                    links.setdefault(lang, title)
        pages.extend(self.versions(links, wanted, variant, "chosen_page"))

        # The uploaded title's own pages, in the same languages.
        if uploaded_title:
            tqid = self.title_item(uploaded_title)
            if tqid and tqid != qid:
                tlinks = self.sitelinks(tqid)
                pages.extend({**p, "entity_id": tqid}
                             for p in self.versions(tlinks, wanted, variant, "uploaded_title"))
            elif tqid and tqid == qid:
                for p in pages:
                    p["role"] = "uploaded_title"
                    p["entity_id"] = tqid

        unique = []
        seen = set()
        for p in pages:
            if p["url"] in seen:
                continue
            seen.add(p["url"])
            unique.append(p)
        return unique


# ---------------------------------------------------------------- HTML to text
from html.parser import HTMLParser

_SKIP_CLASS = ("mw-editsection", "navbox", "metadata", "reflist", "reference", "noprint", "mw-empty-elt",
               "sistersitebox", "side-box", "hatnote", "shortdescription", "mw-references-wrap")
_VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "source", "area", "col"}


class _Text(HTMLParser):
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "ul", "ol", "table",
             "dl", "dt", "dd", "section", "caption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[bool] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            if tag in ("br", "hr") and not self.skip:
                self.out.append("\n")
            return
        a = dict(attrs)
        cls = (a.get("class") or "")
        style = (a.get("style") or "").replace(" ", "")
        skip = (
            tag in ("style", "script", "sup")
            or any(c in cls.split() or c in cls for c in _SKIP_CLASS)
            or "display:none" in style
        )
        self.stack.append(skip)
        if skip:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n" + "=" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n* ")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "hr") and not self.skip:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if not self.stack:
            return
        skip = self.stack.pop()
        if skip:
            self.skip -= 1
            return
        if self.skip:
            return
        if tag in self.BLOCK or tag in ("td", "th", "li"):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html or "")
    text = "".join(parser.out)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        line = re.sub(r"^(?:\|\s*)+", "", line).strip()
        line = re.sub(r"(?:\s*\|)+$", "", line).strip()
        if not line or line in {"*", "|"}:
            continue
        lines.append(line)
    return drop_trailing_sections("\n".join(lines))

