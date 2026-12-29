"""Optional translation of the corrected subtitle, using translated forms from the support document."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any, Callable

from .languages import language_name
from .honorifics import ADDRESS_GUIDANCE
from .support import translation_pairs
from .support_apply import compound_guidance, support_view, window_support
from .windows import LANGUAGE_GUIDANCE, SubtitleBatches, coverage

SYSTEM = (
    "You translate subtitle cues into {language}. Translate each cue in the window, using the neighbouring cues "
    "only as context. Keep every cue id exactly once. Do not merge, split, drop, or renumber cues, and do not "
    "return timestamps. {name_policy} "
    "Preserve quantities, units, signs, decimal points and separate numbers exactly. A short word at the start of a turn keeps the meaning it has when spoken, such as calling someone or reacting. Do not replace that opening word with a different word, such as a copula, that the source does not say. Keep the meaning and tone. Reply with JSON only: "
    "{{\"cues\": [{{\"id\": 1, \"text\": \"...\", \"unsure\": false, \"reason\": \"\"}}]}}"
)

RESEARCHED_NAMES = (
    "Use the researched target-language form when the same person or term is clearly present. "
    "Match spoken names to credited readings. Preserve just the part spoken, including a given name alone. "
    "Keep verified brand spellings inside longer phrases. Translate the surrounding common words "
    "such as business types and job titles naturally into the target language, never a third language. "
    "target_spellings are Latin spellings used in the target article. For a matching phonetic proper name "
    "in context, preserve that spelling instead of inventing a transliteration. Translate ordinary words normally. "
    "For uncertain names keep the spoken form and mark the cue unsure for later verification. "
    "Do not invent a character or force an unrelated match."
)
UNRESEARCHED_NAMES = (
    "There is no separate name lookup. Translate terms and use familiar spellings or transliterations "
    "of proper names in the target language consistently. Keep uncertain names and flag them as unsure. "
    "Never guess a person's gender."
)


@lru_cache(maxsize=2)
def script_converter(target: str):
    """Use a phrase-aware local dictionary, preserving names in other scripts and punctuation."""
    from opencc import OpenCC

    return OpenCC({"zh-Hant": "s2t", "zh-Hans": "t2s"}[target]).convert


def _contains(haystack: str, needle: str) -> bool:
    if not needle:
        return False
    if re.search(r"[A-Za-z]", needle):
        # A Latin name can touch a Chinese character or Japanese particle
        # without a space. It must still be distinct from a longer Latin word.
        adjacent = r"[^\W\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
        return re.search(rf"(?<!{adjacent}){re.escape(needle)}(?!{adjacent})", haystack, re.I) is not None
    return needle in haystack


def _missing_reason(form: str) -> str:
    return f"translated form '{form}' from the support document was not used"


def _inconsistent_reason(source: str, form: str) -> str:
    return f"inconsistent translation: '{source}' is '{form}' in other cues"


def spelling_checks(document):
    """Match only the deterministic glossary checks emitted by this translator."""
    out = {}
    for pair in translation_pairs(document):
        source, form = pair["source"], pair["translated"]
        out[source, _missing_reason(form)] = form
        out[source, _inconsistent_reason(source, form)] = form
    return out


class Translator:
    def __init__(self, llm, window_size: int = 8, context_size: int = 2, max_line_chars: int = 42, max_cps: float = 21.0):
        self.llm = llm
        self.window_size = window_size
        self.context_size = context_size
        self.max_line_chars = max_line_chars
        self.max_cps = max_cps

    def translate(
        self,
        cues: list[dict[str, Any]],
        document: dict[str, Any] | None,
        target_language: str,
        progress: Callable[[float], None] | None = None,
        spoken_language: str | None = None,
        verify_names: bool = True,
    ) -> dict[str, Any]:
        pairs = translation_pairs(document)
        from .languages import japanese_mechanism_allowed, source_is_japanese
        blob = " ".join((c.get("text") or "") for c in cues)
        support = support_view(document, include_readings=japanese_mechanism_allowed(spoken_language, target_language, blob))
        japanese = source_is_japanese(spoken_language, blob)

        def build_messages(win):
            local = win["before"] + win["cues"] + win["after"]
            relevant = window_support(support, local, budget=win["support_budget"])
            payload = {
                "target_language": target_language,
                "support_document": relevant,
                "context_before": [{"id": c["id"], "text": c["text"]} for c in win["before"]],
                "cues": [{"id": c["id"], "text": c["text"]} for c in win["cues"]],
                "context_after": [{"id": c["id"], "text": c["text"]} for c in win["after"]],
            }
            system = SYSTEM.format(language=language_name(target_language),
                                   name_policy=RESEARCHED_NAMES if verify_names else UNRESEARCHED_NAMES)
            system += LANGUAGE_GUIDANCE
            if target_language in {"zh-Hant", "zh-Hans"}:
                if japanese:
                    system += ADDRESS_GUIDANCE
                    for cue in payload["cues"]:
                        if parts := compound_guidance(document, cue["text"], target_language):
                            cue["name_parts"] = parts
                    if any("name_parts" in c for c in payload["cues"]):
                        system += (" For name_parts, copy only 'keep' verbatim. Render the adjacent description "
                                   "in idiomatic Chinese characters. Do not render that description in English.")
                system += (
                    " Write Chinese subtitles without question marks or exclamation marks, including ? ？ ! and ！. "
                    "Carry a question or an exclamation with words, such as a question word or a tone word, not with those marks."
                )
            return [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ]

        batches = SubtitleBatches(self.llm, self.window_size, self.context_size)
        unresolved = []
        texts: dict[int, str] = {}
        flags: list[dict[str, Any]] = []
        for target, guarded, replies, problem in batches.read(cues, build_messages):
            for c in target:
                if replies is None:
                    unresolved.append(c["id"])
                    texts[c["id"]] = c["text"]
                    flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": c["text"], "corrected": None,
                                  "reason": f"translation incomplete: {problem}; kept the corrected original text",
                                  "support_entry": None})
                    continue
                text = guarded[c["id"]]
                texts[c["id"]] = text
                item = replies[c["id"]]
                if item.get("unsure") in (True, "true", "True", 1):
                    flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": c["text"], "corrected": text,
                                  "reason": "translator unsure" + (f": {item.get('reason')}" if item.get("reason") else ""),
                                  "support_entry": None})
                # Glossary enforcement: a source name in the cue must use its translated form.
                for p in pairs:
                    if _contains(c["text"], p["source"]) and not _contains(text, p["translated"]):
                        flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": p["source"], "corrected": text,
                                      "reason": _missing_reason(p["translated"]),
                                      "support_entry": p["source"]})
            if progress:
                progress(len(texts) / len(cues))
        flags.extend(self.readability_flags(cues, texts))
        flags.extend(consistency_flags(cues, texts, document))
        if progress:
            progress(1.0)
        return {"texts": texts, "flags": flags, "coverage": coverage(cues, unresolved)}

    def readability_flags(self, cues, texts) -> list[dict[str, Any]]:
        flags = []
        for c in cues:
            text = texts.get(c["id"], "")
            duration = max(0.001, float(c["end"]) - float(c["start"]))
            longest = max((len(line) for line in text.split("\n")), default=0)
            chars = len(text.replace("\n", ""))
            if longest > self.max_line_chars:
                flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": c["text"], "corrected": text,
                              "reason": f"translated line is too long to read ({longest} characters, limit {self.max_line_chars}); timing kept",
                              "support_entry": None})
            elif chars / duration > self.max_cps:
                flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": c["text"], "corrected": text,
                              "reason": f"translated line reads too fast ({chars / duration:.1f} characters per second); timing kept",
                              "support_entry": None})
        return flags


def consistency_flags(cues, texts, document) -> list[dict[str, Any]]:
    """Flag a character, place, or term translated in different ways, or without its support form."""
    flags: list[dict[str, Any]] = []
    pairs = translation_pairs(document)
    for p in pairs:
        hits = [c for c in cues if _contains(c["text"], p["source"])]
        if len(hits) < 1:
            continue
        missing = [c for c in hits if not _contains(texts.get(c["id"], ""), p["translated"])]
        present = [c for c in hits if _contains(texts.get(c["id"], ""), p["translated"])]
        if missing and present:
            for c in missing:
                flags.append({"cue_id": c["id"], "kind": "translation_flag", "original": p["source"],
                              "corrected": texts.get(c["id"]),
                              "reason": _inconsistent_reason(p["source"], p["translated"]),
                              "support_entry": p["source"]})
    # Without glossary forms, compare repeated capitalised source names across cues by their translations is not
    # reliable, so only glossary-backed names are checked for consistency.
    return flags
