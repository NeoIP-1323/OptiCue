"""Language codes offered at upload, and comparison with the spoken language."""
from __future__ import annotations

LANGUAGES: dict[str, str] = {
    "en": "English",
    "zh-Hant": "Traditional Chinese",
    "zh-Hans": "Simplified Chinese",
    "yue": "Cantonese",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
    "ar": "Arabic",
    "hi": "Hindi",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "ms": "Malay",
    "tr": "Turkish",
    "nl": "Dutch",
    "pl": "Polish",
}

# Wikidata / Wikipedia language codes for translated labels.
WIKI_LANG = {
    "zh-Hant": "zh-hant",
    "zh-Hans": "zh-hans",
    "yue": "zh-yue",
}

_ALIASES = {
    "english": "en", "en-us": "en", "en-gb": "en",
    "chinese": "zh", "mandarin": "zh", "zh": "zh", "zh-cn": "zh-Hans", "zh-tw": "zh-Hant",
    "zh-hk": "zh-Hant", "zh-hant": "zh-Hant", "zh-hans": "zh-Hans",
    "traditional chinese": "zh-Hant", "simplified chinese": "zh-Hans",
    "cantonese": "yue", "yue": "yue",
    "japanese": "ja", "korean": "ko", "french": "fr", "german": "de", "spanish": "es",
    "italian": "it", "portuguese": "pt", "russian": "ru", "arabic": "ar", "hindi": "hi",
    "thai": "th", "vietnamese": "vi", "indonesian": "id", "malay": "ms", "turkish": "tr",
    "dutch": "nl", "polish": "pl",
}


def normalize_target(value: str | None) -> str | None:
    """Return 'none', a supported language code, or None if unsupported."""
    if value is None or value.strip() == "":
        return "none"
    v = value.strip()
    if v.lower() in {"none", "no", "no translation"}:
        return "none"
    for code in LANGUAGES:
        if code.lower() == v.lower():
            return code
    alias = _ALIASES.get(v.lower())
    if alias in LANGUAGES:
        return alias
    return None


def normalize_spoken(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if v.lower() in _ALIASES:
        return _ALIASES[v.lower()]
    for code in LANGUAGES:
        if code.lower() == v.lower():
            return code
    return v.lower()


def chinese_conversion(target: str, source: str | None) -> bool:
    """An explicit script is a real output choice, even for unspecified Chinese."""
    code = normalize_spoken(source)
    return (target in {"zh-Hant", "zh-Hans"} and code in {"zh", "zh-Hant", "zh-Hans"}
            and code != target)


def same_language(target: str, spoken: str | None) -> bool:
    """True when the chosen translation language is the spoken language."""
    if not spoken or target == "none":
        return False
    s = normalize_spoken(spoken)
    if s is None:
        return False
    if s == target:
        return True
    chinese = {"zh", "zh-Hant", "zh-Hans"}
    return s in chinese and target in chinese


# Names Qwen3-ASR accepts when a spoken language is chosen instead of detected.
SPEECH_LANGUAGE_NAMES = {
    "en": "English",
    "zh-Hant": "Chinese",
    "zh-Hans": "Chinese",
    "zh": "Chinese",
    "yue": "Cantonese",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "pt": "Portuguese",
    "ru": "Russian",
    "ar": "Arabic",
    "hi": "Hindi",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "ms": "Malay",
    "tr": "Turkish",
    "nl": "Dutch",
    "pl": "Polish",
}


def normalize_requested_spoken(value: str | None) -> str | None:
    """Return None for auto detect, a supported code, or '' if unsupported."""
    if value is None:
        return None
    v = value.strip()
    if v == "" or v.lower() in {"auto", "detect", "auto detect", "autodetect"}:
        return None
    code = normalize_spoken(v)
    if code in SPEECH_LANGUAGE_NAMES:
        return code
    if v in LANGUAGES:
        return v
    return ""


def speech_language_name(code: str | None) -> str | None:
    if not code:
        return None
    return SPEECH_LANGUAGE_NAMES.get(code)


def language_name(code: str) -> str:
    return LANGUAGES.get(code, code)


def wiki_lang(code: str) -> str:
    return WIKI_LANG.get(code, code.lower())


def is_japanese_language(code: str | None) -> bool:
    """True when a language code or name is Japanese."""
    if not code:
        return False
    normalized = normalize_spoken(code) or ""
    value = str(normalized).strip().lower().replace("_", "-")
    return value == "ja" or value.startswith("ja-") or value == "japanese"


def source_is_japanese(spoken: str | None, text: str = "") -> bool:
    """The video language is Japanese, or it is unknown and the source text contains kana."""
    if is_japanese_language(spoken):
        return True
    if spoken:
        return False
    import re
    return bool(re.search(r"[\u3040-\u30ff]", text or ""))


def japanese_mechanism_allowed(spoken: str | None, target: str | None, text: str = "") -> bool:
    """Japanese-only mechanisms run only when the source language or the chosen subtitle language is Japanese."""
    return source_is_japanese(spoken, text) or is_japanese_language(target)
