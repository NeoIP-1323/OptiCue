"""Turn an upload title or filename into the title the research agent searches."""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import PureWindowsPath

_GENERIC = {
    "clip", "sample", "sample video", "sample_video", "video", "upload", "movie",
    "test", "untitled", "recording", "audio", "output", "media", "file",
}
_MEDIA_EXT = re.compile(r"\.(mp4|mkv|mov|webm|avi|m4v|wav|mp3|m4a|flac|aac)$", re.I)
_CAMERA = re.compile(r"^(vid|img|dsc|mov|mvi|pxl)[-_ ]?\d+", re.I)
_HAN = re.compile(r"[\u3400-\u9fff]")
_BRACKET = re.compile(r"\[([^\[\]]+)\]|【([^【】]+)】")
_RELEASE_GROUP = re.compile(r"[\w .+-]+[-_ ](?:raws?|subs?|fansub)", re.I)
_TECH = re.compile(
    r"(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|[48]k|uhd|hdr(?:10\+?)?|sdr|"
    r"bd(?:rip|remux)?|blu[ .-]?ray|dvd(?:rip)?|web[ .-]?(?:dl|rip)|hdtv|"
    r"(?:h|x)[.]?26[45]|hevc|avc|av1|vp9|\d{1,2}bit|"
    r"(?:aac|flac|e?ac3|dts(?:-hd)?|truehd|atmos|opus)(?:[x×]\d{1,2})?|[257]\.1|[0-9a-f]{8})"
    r"(?=$|[\s._+/-])", re.I,
)
_TRAILING_TAGS = re.compile(r"[\s._-]+(?:" + _TECH.pattern + r"[\s._+-]*)+$", re.I)
_RELEASE_YEAR = re.compile(r"\s*[\[(]((?:18|19|20)\d{2})[\])]\s*$")
# Require a *pair* of recognisable times. A year, duration or sequence number
# alone is often part of the work's name.
_TIME = r"(?:\d{1,3}h)?\d{1,3}(?:m|:\s*)[0-5]\d(?:s|:\s*[0-5]\d)?(?:[.,]\d{1,3})?"
_RANGE = re.compile(
    rf"[\s_.\[(–—-]+{_TIME}\s*(?:[-–—~〜]|to)\s*{_TIME}[\])\s]*$", re.I,
)
_CLIP_NOTE = re.compile(
    r"(?:[\s_.–—-]+(?:long|short|test|sample|edited|raw|audio|video))*"
    r"[\s_.–—-]+(?:errors?|clips?|samples?|excerpts?|highlights?|outtakes?|test|preview|片段|剪輯|剪辑)"
    r"(?:[\s_.-]*\d+)?$", re.I,
)
_EDIT_MARKER = re.compile(
    r"\b(?:clip|scene|reel|sample|test|preview|draft|excerpt|errors?|outtakes?|highlights?|"
    r"trailer|teaser|promo|recording|upload|subtitles?|trimmed|trimming|extract|edit|cut)\b|"
    r"片段|剪輯|剪辑|預告|预告|切り抜き|抜粋", re.I,
)
_PATH = re.compile(r"(?:^|[\s(])(?:[a-z]:\s*[/\\]|[/\\]|[\w+.-]+:\s*//)|\\|(?:^|/)\.\.?/", re.I)
_IDENTITY = re.compile(r"\b(?:\d{4}|s\d+e\d+|(?:part|episode|chapter|volume)\s*[\divx]+)\b", re.I)
_INCOMPLETE = re.compile(r"(?:^|\s)(?:a|an|the|of|for|and|or|to|in|with|on|by)$", re.I)
_EDITION = re.compile(
    r"(?:director['’]?s|theatrical|extended|final|uncut)[ ._-]+(?:cut|edition|version)|"
    r"(?:special|collector['’]?s|limited|unrated)[ ._-]+edition", re.I,
)
_EMBEDDED_READING = re.compile(
    r"(?<=[\u3400-\u9fff])\s*(?:〈[A-Za-z][A-Za-z' .-]{1,30}〉|"
    r"\([A-Za-z][A-Za-z' .-]{1,30}\)|-[A-Za-z][A-Za-z' .]{1,30}-)"
    r"(?=\s*[~〜:]\s*[\u3400-\u9fff]{2,})"
)


def normalize_title(title: str) -> str:
    """Normalize punctuation without changing the user's spelling or script."""
    text = (title or "").strip()
    text = text.replace("：", ": ").replace("﹕", ": ")
    text = unicodedata.normalize("NFKC", text)
    text = _MEDIA_EXT.sub("", text)
    text = re.sub(r"\s*:\s*", ": ", text)
    text = re.sub(r"\s+", " ", text).strip(" .-_")
    return text


def clean_release_title(title: str) -> str:
    """Remove only recognized file metadata. Preserve years, episode numbers and title text."""
    def strip_tag(match):
        token = (match[1] or match[2]).strip()
        rest = _TECH.sub("", token)
        if not rest.strip(" ./_+-") or _RELEASE_GROUP.fullmatch(token):
            return " "
        return match[0]

    text = normalize_title(title)
    cleaned = normalize_title(_BRACKET.sub(strip_tag, text))
    # A standalone work can itself be named after an edition. Remove only
    # bracketed edition qualifiers following a separate, meaningful title.
    cleaned = normalize_title(_BRACKET.sub(
        lambda m: " " if m.start() and _EDITION.fullmatch((m[1] or m[2]).strip()) else m[0], cleaned
    ))
    without_tags = _TRAILING_TAGS.sub("", cleaned)
    if without_tags != cleaned:
        cleaned = normalize_title(re.sub(r"[._]+", " ", without_tags))
    bracket = _BRACKET.fullmatch(cleaned)
    if bracket:
        return (bracket[1] or bracket[2]).strip()
    return cleaned


@lru_cache(maxsize=2)
def _converter(mode: str):
    try:
        from opencc import OpenCC
        return OpenCC(mode).convert
    except (ImportError, OSError):
        # Existing Windows installations may predate the portable dependency.
        import sys
        if sys.platform != "win32":
            return lambda text: text
        import ctypes
        convert = ctypes.windll.kernel32.LCMapStringEx
        flags = 0x02000000 if mode == "t2s" else 0x04000000

        def native(text):
            length = convert("zh-CN", flags, text, -1, None, 0, None, None, 0)
            if not length:
                return text
            buf = ctypes.create_unicode_buffer(length)
            return buf.value if convert("zh-CN", flags, text, -1, buf, length, None, None, 0) else text
        return native


def title_key(title: str) -> str:
    """Compare script variants for lookup only. Never rewrite subtitle text with this."""
    text = normalize_title(title).casefold()
    if _HAN.search(text):
        text = _converter("t2s")(text)
    return re.sub(r"[^\w+#]|_", "", text)


def title_without_reading(title: str) -> str:
    """A CJK page may add a Latin reading between its title and subtitle.

    Require both surrounding parts to match. Edition suffixes and standalone
    Latin words elsewhere are not removed.
    """
    return _EMBEDDED_READING.sub("", normalize_title(title))


def release_year(title: str) -> str | None:
    year = _RELEASE_YEAR.search(title)
    return year[1] if year else None


def title_queries(title: str) -> list[str]:
    """Ordered, locally derived searches. Never send arbitrary fragments of dialogue."""
    if (len(title) > 320 or "\n" in title or "\r" in title
            or _PATH.search(unicodedata.normalize("NFKC", title).replace(" / ", " | "))):
        return []
    main = clean_release_title(title)
    shortened = _RANGE.sub("", main).rstrip(" .-_")
    alternate = None
    if shortened != main:
        # An editing label can also be the title's final word. Avoid leaving
        # just an article or a dangling connector, and retain an ambiguous
        # single-word suffix as a possible title after removing the times.
        note = _CLIP_NOTE.search(shortened)
        main = clean_release_title(shortened[:note.start()] if note else shortened)
        if note and _INCOMPLETE.search(main):
            main = clean_release_title(shortened)
        elif note and not release_year(main) and re.fullmatch(r"\s+\w+", note[0]):
            alternate = clean_release_title(shortened)
        if main.casefold() in _GENERIC:
            return []
    if not main or not title_key(main):
        return []
    bases = [main]
    # Distributors sometimes insert a medium label between the series and
    # film subtitle. Keep the exact input first and both sides in the variant.
    parts = re.split(r"(?:\s*[:–—-]\s*|\s+)the\s+(?:movie|film)(?:\s*[:–—-]\s*|\s+)",
                     main, flags=re.I)
    if len(parts) == 2 and all(len(title_key(part)) >= 3 for part in parts):
        bases.append(": ".join(parts))
    if release_year(main):
        without_year = _RELEASE_YEAR.sub("", main)
        if len(title_key(without_year)) >= 2:
            bases.append(without_year)
    if alternate:
        bases.append(alternate)
    labels = [m[1] or m[2] for m in _BRACKET.finditer(main)]
    if len(labels) > 1 and not _BRACKET.sub("", main).strip():
        bases.extend(value.strip() for value in labels[1:] if len(title_key(value)) >= 3)
    # Some release names enclose an alternate title in tildes or name both
    # the series and film. Do not treat any arbitrary substring as a title.
    for part in re.split(r"[~〜]|[ ]+[|/][ ]+", main):
        part = part.strip(" ._-")
        if part != main and len(title_key(part)) >= (2 if _HAN.search(part) else 5):
            bases.append(part)
    queries = list(dict.fromkeys(bases))
    for part in reversed(bases):
        if _HAN.search(part) and not re.search(r"[\u3040-\u30ff]", part):
            for mode in ("t2s", "s2t"):
                alt = _converter(mode)(part)
                if alt not in queries:
                    queries.append(alt)
    return queries


def selected_title(proposal: str, queries: list[str]) -> str | None:
    """Resolve a model request to local text. Never forward generated wording.

    Approved variants can use a different script or punctuation. Further
    shortening is limited to complete spans beside identifiable editing notes.
    A substring alone might identify a different work, especially a sequel.
    """
    if not queries or not isinstance(proposal, str) or not 1 <= len(proposal) <= 320:
        return None
    if _PATH.search(proposal.replace(" / ", " | ")) or "\n" in proposal or "\r" in proposal:
        return None
    query = normalize_title(proposal)
    if query in queries:
        return query
    key = title_key(query)
    for variant in queries:
        if key and key == title_key(variant):
            return variant
    main = queries[0]
    if (not key or len(key) < (2 if _HAN.search(query) else 5) or query.casefold() in _GENERIC
            or _INCOMPLETE.search(query)):
        return None
    match = re.search(r"(?<!\w)" + re.escape(query) + r"(?!\w)", main, re.I)
    if match is None or release_year(main):
        return None
    for side in (main[:match.start()], main[match.end():]):
        side = side.replace("_", " ").strip(" .-–—[]()")
        if not side:
            continue
        if not _EDIT_MARKER.search(side) or _IDENTITY.search(side):
            return None
    tail = main[match.end():].lstrip()
    if re.match(r"^(?::|[0-9]+\b|[ivx]+\b)", tail, re.I):
        return None
    return match[0]


def title_from_filename(filename: str) -> str | None:
    """Use the uploaded filename as the title when the user left the title blank."""
    # PureWindowsPath handles both Windows and POSIX separators, even in Docker.
    stem = PureWindowsPath(filename or "").name
    stem = _MEDIA_EXT.sub("", stem)
    cleaned = clean_release_title(stem)
    if not cleaned:
        return None
    key = cleaned.casefold().replace("_", " ").replace("-", " ")
    key = re.sub(r"\s+", " ", key).strip()
    if key in _GENERIC or _CAMERA.match(cleaned):
        return None
    if len(cleaned) < 2:
        return None
    return cleaned
