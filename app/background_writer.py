
"""Gemma reads the fetched pages and writes the background document.

The pages are split into chunks that fit the local model context. Gemma keeps one
compact draft and updates it after each chunk. Code then checks that every saved
spelling appears on the fetched pages, and gives Gemma one chance to correct it.
"""
from __future__ import annotations

import re
from typing import Any

from .progress import note_retry
from .llm import LLMError, extract_json



def estimate_tokens(text: str) -> int:
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    other = len(text) - ascii_chars
    return int(ascii_chars / 3.2 + other * 1.1) + 1


def split_sections(text: str) -> list[str]:
    sections: list[str] = []
    current: list[str] = []
    for line in (text or "").splitlines():
        if re.match(r"^={2,5}\s*.+?\s*={2,5}$", line.strip()) and current:
            sections.append("\n".join(current))
            current = []
        current.append(line)
    if current:
        sections.append("\n".join(current))
    return sections


def _split_long(section: str, budget: int) -> list[str]:
    """Bound prompts even for a whole article in a single unbroken paragraph."""
    if budget < 2:
        raise ValueError("The page budget must accommodate at least one character.")
    parts = []
    start = 0
    while start < len(section):
        cost = 0
        boundary = None
        for pos in range(start, len(section)):
            char = section[pos]
            # In units of 1/80 token, matching estimate_tokens without round-off.
            cost += 25 if char.isascii() else 88
            if cost >= budget * 80:
                if boundary and boundary - start >= (pos - start) // 2:
                    pos = boundary
                parts.append(section[start:pos])
                start = pos
                break
            if char.isspace() or char in ".!?。！？":
                boundary = pos + 1
        else:
            parts.append(section[start:])
            break
    return parts



def _norm(text: str) -> str:
    text = str(text or "").casefold()
    text = re.sub(r"[\u2018\u2019\u02bc]", "'", text)
    return re.sub(r"\s+", " ", text).strip()


def _tight(text: str) -> str:
    return re.sub(r"\s+", "", _norm(text))


def spelling_on_pages(spelling: str, pages: list[dict[str, Any]], cited: str | None = None) -> bool:
    """True when the spelling appears on a fetched page after light whitespace and case normalization.

    When a citation names a fetched page, that page is checked first; any fetched page is accepted
    because the same spelling may be written on another fetched page of the same work.
    """
    want = _norm(spelling)
    if not want:
        return False
    tight = _tight(spelling)
    ordered = list(pages)
    if cited:
        ordered.sort(key=lambda p: 0 if cited in {p.get("url"), p.get("title")} else 1)
    for page in ordered:
        text = page.get("text") or ""
        if want in _norm(text):
            return True
        if len(tight) >= 2 and tight in _tight(text):
            return True
    return False




_HAN = re.compile(r"[\u3400-\u9fff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")


def translated_script_ok(text: str, target_language: str) -> bool:
    """Reject a translated form written in another language's script.

    Only languages with a distinct script are checked. A Latin-script translation language is not checked.
    """
    code = (target_language or "").lower()
    value = text or ""
    if code.startswith("zh") or code == "yue":
        return bool(_HAN.search(value)) and not _KANA.search(value)
    if code == "ja":
        return bool(_HAN.search(value) or _KANA.search(value))
    if code == "ko":
        return bool(_HANGUL.search(value))
    return True




WRITER_NUM_CTX = 8192
WRITER_NUM_PREDICT = 900


def _ask(llm, messages, schema=None) -> Any:
    kwargs = {"json_mode": True, "num_ctx": WRITER_NUM_CTX, "num_predict": WRITER_NUM_PREDICT}
    if schema is not None:
        kwargs["schema"] = schema
    try:
        reply = llm.chat(messages, **kwargs)
    except TypeError:
        reply = llm.chat(messages, json_mode=True)
    content = reply.get("content") if isinstance(reply, dict) else None
    if not isinstance(content, str):
        raise ValueError("Missing response text")
    try:
        parsed = extract_json(content)
    except ValueError:
        raise ValueError(f"Invalid JSON ({len(content)} characters)") from None
    if not isinstance(parsed, dict):
        raise ValueError("Expected one response object")
    for key in ("terms", "characters"):
        if key in parsed and (not isinstance(parsed[key], list) or not all(isinstance(s, str) for s in parsed[key])):
            raise ValueError(f"Invalid {key} list")
    return parsed


def _ask_with_retry(llm, messages, schema, log, label) -> Any:
    """One retry when the reply is not valid JSON. A model error is not retried here."""
    try:
        return _ask(llm, messages, schema)
    except ValueError as exc:
        log.setdefault("writer_errors", []).append(f"{label}: {exc}")
    except LLMError as exc:
        log.setdefault("writer_errors", []).append(f"{label}: {exc}")
        return None
    retry = list(messages) + [{"role": "user", "content": "Your previous reply was not valid JSON. Return only one JSON object, with no other text."}]
    try:
        note_retry()
        value = _ask(llm, retry, schema)
        log.setdefault("writer_retries", []).append(label)
        return value
    except (LLMError, ValueError) as exc:
        log.setdefault("writer_errors", []).append(f"{label} retry: {exc}")
        return None


