"""Grammar and logic double check, run in cue windows. The model decides; code enforces the rules."""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from typing import Any, Callable

from .candidates import find_candidates
from .phonetic import closeness, normalize, similarity, spelling_similarity
from .support import support_forms
from .spaced_numbers import join_spaced_digits
from .support_apply import compound_guidance, window_support
from .honorifics import ADDRESS_GUIDANCE
from .windows import LANGUAGE_GUIDANCE, SubtitleBatches, coverage
from .japanese import (
    NEAR_THRESHOLD,
    best_support_match,
    contained_support_form,
    find_japanese_name_spans,
    has_japanese,
    japanese_support_forms,
    normalize_reading,
    strip_name_affixes,
    subtitle_reading,
)

CHINESE_MARKS_NOTE = (
    "Use the selected display style for Chinese subtitles. Keep the meaning of pauses. Subtitles "
    "will omit sentence punctuation. Avoid adding full stops or commas, including 。 、 ， and ．. "
    "Do not put question marks or exclamation marks back, including ? ？ ! and ！. "
    "A question or an exclamation is carried by words, not by those marks. "
)


_NEGATION = re.compile(
    r"\b(?:no|not|never|cannot|nothing|without|neither|nunca|jamais|pas|nicht|kein)\b"
    r"|n['’]t\b|[未無无沒没不別别勿]|ない|ません|なかった|じゃない|ずに|ぬ\b|안\s|없|않", re.I,
)
_TIME_QUANTITY = re.compile(
    r"\d+\s*(?:年|月|週|周|日|天|小時|小时|時間|分|秒|년|월|일|시간|years?\b|months?\b|weeks?\b|days?\b|hours?\b|minutes?\b|seconds?\b)",
    re.I,
)


_INDIRECT = re.compile(
    r"(?:なく(?:ては|ちゃ|っちゃ)|なきゃ|ないと|なければ|ませんか|じゃない|ではない|"
    r"\b(?:wouldn['’]t|shouldn['’]t|isn['’]t|couldn['’]t|can['’]t)\b|難道|难道|豈不是|岂不是)", re.I
)


def _review_hints(source):
    """Ask about the meaning without injecting a translation into the prompt."""
    hints = []
    if _TIME_QUANTITY.search(source):
        hints.append("Use the whole exchange to determine which event the duration refers to. "
                     "Is the interval elapsed, upcoming or approximate? Check modifier attachment.")
    if _INDIRECT.search(source):
        hints.append("Is this turn praise, a request, an obligation, a question or a prohibition? "
                     "Resolve the idiom in context before deciding whether a negative is intended.")
    return hints


def _numbers(text):
    normalized = unicodedata.normalize("NFKC", text).replace("−", "-")
    normalized = re.sub(r"(?:負|负|\bminus\b|\bnegative\b)\s*(?=\d)", "-", normalized, flags=re.I)
    return re.findall(r"[+-]?\d+(?:[.,]\d+)?%?", join_spaced_digits(normalized))


def _changed_known_number(cue, proposal):
    numbers = _numbers(cue.get("source_text") or cue["text"])
    suggested = _numbers(proposal)
    return suggested != numbers and suggested != _numbers(cue["text"])


def _number_flag(cue):
    return {"cue_id": cue["id"], "kind": "grammar_flag", "original": cue["text"], "corrected": None,
            "reason": "Kept the source number because the proposed edit changed it.", "support_entry": None}


def _linked_name_parts(document):
    """Pair explicit short and full forms from the same linked cast credit."""
    if not document or document.get("status") != "saved":
        return []
    linked = {p.get("url") for p in document.get("related_sources") or []}
    linked.add(document.get("source"))
    linked.discard(None)
    pairs = [p for p in (document.get("translations") or {}).get("characters", [])
             if p.get("credit") and p.get("source") and p.get("translated")
             and p.get("evidence_url") in linked and p.get("reading_url") in linked]
    full = {p["credit"]: p for p in pairs if p.get("part") == "full" and p["credit"] == p["source"]}
    parts = []
    for part in pairs:
        whole = full.get(part["credit"])
        if not whole or part.get("part") not in {"family", "given"}:
            continue
        if all(part[k] in whole[k] and part[k] != whole[k] for k in ("source", "translated")):
            parts.append((whole, part))
    return parts


def _name_expansion_flag(cue, proposal, parts):
    """A full cast credit identifies the speaker's referent, not the words spoken."""
    if not parts or not cue.get("source_text") or proposal == cue["text"]:
        return None
    before, after, source = map(normalize, (cue["text"], proposal, cue["source_text"]))
    reading = None
    for whole, part in parts:
        full = whole["translated"]
        if full not in after or full in before or part["translated"] not in before:
            continue
        if whole["source"] in source:
            continue
        if reading is None:
            reading = subtitle_reading(source)
        full_sound = normalize_reading(whole.get("reading"))
        short_sound = normalize_reading(part.get("reading"))
        if full_sound and full_sound in reading:
            continue
        if part["source"] in source or (short_sound and short_sound in reading):
            return {"cue_id": cue["id"], "kind": "grammar_flag", "original": cue["text"],
                    "corrected": None, "support_entry": whole["credit"],
                    "reason": "Kept the spoken name because the proposed edit added an unspoken name part."}
    return None


def _polarity_flag(cue, proposal):
    """Different languages can use opposite constructions. Request review instead of forcing a rewrite."""
    source = cue.get("source_text") or cue["text"]
    original = bool(_NEGATION.search(cue["text"]))
    if original == bool(_NEGATION.search(source)) and original != bool(_NEGATION.search(proposal)):
        return {"cue_id": cue["id"], "kind": "grammar_flag", "original": cue["text"], "corrected": proposal,
                "reason": "Review this change in negation against the spoken meaning.", "support_entry": None}
    return None


def meaning_risks(source, text, target_language):
    risks = set()
    if _numbers(source) != _numbers(text):
        risks.add("numbers")
    if bool(_NEGATION.search(source)) != bool(_NEGATION.search(text)):
        risks.add("negation")
    if (target_language or "").startswith("zh") and re.search(r"[ぁ-ゖァ-ヺ]", text):
        risks.add("source script")
    return risks


def focused_review_ids(cues, flags, max_line: int, target_language: str | None = None) -> set[int]:
    """Choose suspicious lines before splitting or renumbering any cues.

    Translator uncertainty and glossary conflicts are already recorded by the
    translator. Name near-matches are added by GrammarChecker during its own
    candidate scan. No LLM calls are needed to build this set.
    """
    ids = {c["id"] for c in cues}
    selected = {r["cue_id"] for r in flags if r.get("kind") == "translation_flag"
                and r.get("cue_id") in ids and not r.get("reason", "").startswith("replaced an original-language")}
    previous = ""
    for c in cues:
        text = c["text"].strip()
        source = c.get("source_text", "")
        visible = "".join(text.split())
        norm = visible.casefold()
        suspicious = (
            not visible
            or any(len(line) > max_line for line in text.splitlines())
            or len(visible) / max(0.04, c["end"] - c["start"]) > 25
            or (len(norm) >= 6 and norm == previous)
            or re.search(r"\b(\w+)\b(?:\s+\1\b){2,}", text, re.IGNORECASE)
            or re.search(r"(?:\[inaudible\]|\[unclear\]|\?{3}|\ufffd)", text, re.IGNORECASE)
        )
        if source:
            source_length = len("".join(source.split()))
            # These signals request a bilingual check. They never rewrite words.
            suspicious = suspicious or (
                meaning_risks(source, text, target_language)
                or _INDIRECT.search(source)
                or (source != text and (_TIME_QUANTITY.search(source) or _TIME_QUANTITY.search(text)))
                or (source_length >= 12 and len(visible) * 5 < source_length)
                or (len(visible) >= 16 and len(visible) > 5 * max(1, source_length))
            )
        if suspicious:
            selected.add(c["id"])
        previous = norm
    return selected

SYSTEM = (
    "You read the subtitle window and fix words and sentences so they make sense. "
    "You check subtitle cues for transcription mistakes, grammar, and sentence logic. You receive the cues to check, "
    "nearby context, the source-language text of each cue when the cues are a translation, "
    "likely name mistakes found by code, and a support document of researched characters, places, and terms when one exists. "
    "Speech recognition often writes a wrong word that sounds similar, or a wrong name or term. "
    "For each cue, read the neighbouring lines and decide whether a word is wrong. Change only clear errors. "
    "Compare the names and terms in the subtitle with the researched names and terms in the support document. "
    "Replace a word with a researched name or term only when the reading is close, or when the source-language text "
    "on that same line is clearly that name or term. Do not replace a word with a researched name or term because "
    "the nearby lines or the support document seem to point to it, when the word does not sound or read the same "
    "and the source on that line is not clearly that name or term. "
    "Each cue is given with the source-language text of that same cue. Check that the cue matches its own source text. "
    "If a cue does not match its source, correct the cue so it says what its source says, including a number, "
    "a greeting, or words that belong to a neighbouring cue. "
    "Use source-language text to see what was spoken. Preserve verified names in the chosen language. "
    "Also correct an ordinary transcribed word that does not make sense with the neighbouring lines, including a "
    "repeated word or a stray leftover syllable, when the correction restores what the line says. "
    "Do not paraphrase, restyle, or replace a phrase with a different expression that means something else. "
    "Keep the spoken wording unless a word is clearly wrong. Do not change a line that already makes sense. "
    "Never invent a name or term that is not in the support document. If a suspicious name or term cannot be matched "
    "to an entry, or it is unclear which one was meant, keep the original word and flag the cue. "
    "Return the text of every cue in the window exactly once, by cue id. Do not return timestamps. "
    "Preserve quantities, units, signs, decimal points and separate numbers exactly. Compare the start of each delivered line with the start of the source words of the same cue. If a short opening word of the turn was replaced by a different word, such as a copula, that the source does not say, correct the opening so it keeps the spoken meaning. Do not merge, split, drop, or renumber cues. "
    "Reply with JSON only: {\"cues\": [{\"id\": 1, \"text\": \"...\", "
    "\"changes\": [{\"original\": \"...\", \"corrected\": \"...\", \"reason\": \"...\"}], "
    "\"flags\": [{\"original\": \"...\", \"reason\": \"...\"}]}]}"
)


REVIEW_SYSTEM = (
    "You review a finished subtitle once. Each cue is given with the source-language text of that same cue. "
    "Check whether each subtitle line matches the source text of the same cue. "
    "Look for a line that no longer matches its source, including a number that is wrong, a greeting that is missing "
    "or changed, and text that moved to another cue, so that one cue holds words whose source is in a neighbouring cue. "
    "Correct only a clear mismatch with the source of that cue. You may put words back into the neighbouring cue "
    "whose source has them, but return every cue id exactly once and do not return timestamps. "
    "Preserve quantities, units, signs, decimal points and separate numbers exactly. Compare the start of each delivered line with the start of the source words of the same cue. If a short opening word of the turn was replaced by a different word, such as a copula, that the source does not say, correct the opening so it keeps the spoken meaning. Do not merge, split, drop, or renumber cues, and do not leave a cue empty. "
    "Replace a word with a researched name or term only when the reading is close, or when the source text on that "
    "same line is clearly that name or term. "
    "Do not paraphrase, restyle, or change a line that already matches its source. "
    "Preserve verified names in the chosen language. "
    "Reply with JSON only: {\'cues\': [{\'id\': 1, \'text\': \'...\', \'reason\': \'...\'}]}"
)

WORD = re.compile(r"\S+")


def _core(token: str) -> str:
    return token.strip(".,!?;:\"'“”‘’()[]{}…-—")


class GrammarChecker:
    def __init__(self, llm, window_size: int = 8, context_size: int = 2):
        self.llm = llm
        self.window_size = window_size
        self.context_size = context_size
        self.chinese_marks_removed = False
        self.japanese_readings = True
        self.spoken_language = None
        self.target_language = None
        self.unavailable: str | None = None
        self.view = {}
        self.name_parts = []


    def _set_japanese_readings(self, cues, spoken_language, target_language):
        """Japanese reading checks run only when the source or the chosen subtitle language is Japanese."""
        from .languages import japanese_mechanism_allowed, source_is_japanese
        self.spoken_language = spoken_language
        self.target_language = target_language
        if spoken_language is None and target_language is None:
            blob = " ".join((c.get("source_text") or c.get("text") or "") for c in cues or [])
            self.japanese_readings = source_is_japanese(None, blob)
            return
        blob = " ".join((c.get("source_text") or "") for c in cues or [])
        self.japanese_readings = japanese_mechanism_allowed(spoken_language, target_language, blob)

    def check(
        self,
        cues: list[dict[str, Any]],
        document: dict[str, Any] | None,
        *,
        only_ids: set[int] | None = None,
        progress: Callable[[float], None] | None = None,
        selected: Callable[[int], None] | None = None,
        chinese_marks_removed: bool = False,
        spoken_language: str | None = None,
        target_language: str | None = None,
    ) -> dict[str, Any]:
        """cues: [{'id','start','end','text'}]. Returns new texts, records, and rejected windows."""
        self.chinese_marks_removed = chinese_marks_removed
        self._set_japanese_readings(cues, spoken_language, target_language)
        self.document = document
        self.all_cues = cues
        self.name_parts = _linked_name_parts(document) if self.japanese_readings else []
        self.view = _doc_view(document, include_readings=self.japanese_readings)
        self.positions = {c["id"]: i for i, c in enumerate(cues)}
        candidates = find_candidates(cues, document, japanese_readings=self.japanese_readings)
        forms = support_forms(document)
        if only_ids is not None:
            # Review just flagged cues, each with its own neighbouring dialogue.
            only_ids = only_ids | candidates.keys()
            targets = [c for c in cues if c["id"] in only_ids]
        else:
            targets = cues
        if selected:
            selected(len(targets))
        texts: dict[int, str] = {}
        records: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        jp_forms = japanese_support_forms(document)
        done = 0

        def build_messages(win):
            return self._check_messages(win, only_ids, candidates)

        batches = SubtitleBatches(self.llm, self.window_size, self.context_size,
                                  optional=True, unavailable=self.unavailable)
        for target, guarded, replies, problem in batches.read(targets, build_messages):
            self.unavailable = batches.unavailable
            self._apply_window(
                target, guarded, replies, problem, candidates, forms, jp_forms,
                texts, records, rejected,
            )
            if progress:
                done += len(target)
                progress(done / max(1, len(targets)))
        unresolved = [cid for rejection in rejected for cid in rejection["cue_ids"]]
        return {"texts": texts, "records": records, "rejected": rejected, "candidates": candidates,
                "coverage": coverage(targets, unresolved),
                "selected_count": len(targets)}

    def _language_guidance(self):
        guidance = LANGUAGE_GUIDANCE
        if self.target_language not in (None, "none"):
            guidance += (
                " Preserve a spoken given name or family name alone. Never expand it to the full cast credit. "
                "Translate common descriptors adjacent to a brand into the target language, preserving the brand itself."
            )
        if self.japanese_readings and self.target_language in {"zh-Hant", "zh-Hans"}:
            guidance += ADDRESS_GUIDANCE
        return guidance

    def _review_messages(self, win):
        """Compare each translated cue with the corresponding source line."""
        def beside(c):
            item = {"id": c["id"], "text": c["text"], "source_text": c.get("source_text") or ""}
            if hints := _review_hints(item["source_text"]):
                item["questions"] = hints
            if parts := compound_guidance(self.document, item["source_text"], self.target_language):
                item["name_parts"] = parts
                item.setdefault("questions", []).append(
                    "Only the indicated name is verified. Is the adjacent description in Chinese characters?"
                )
            return item

        payload = {
            "target_language": self.target_language,
            "support_document": window_support(self.view, win["before"] + win["cues"] + win["after"],
                                               budget=win["support_budget"]),
            "context_before": [beside(c) for c in win["before"]],
            "cues": [beside(c) for c in win["cues"]],
            "context_after": [beside(c) for c in win["after"]],
        }
        return [
            {"role": "system", "content": (CHINESE_MARKS_NOTE if self.chinese_marks_removed else "") + REVIEW_SYSTEM + self._language_guidance()},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]

    def review_finished(self, cues, document, *, chinese_marks_removed=False, spoken_language=None,
                        target_language=None, progress=None):
        """One read of the finished subtitle, with the source text beside each cue.

        The finished subtitle is read once, in windows when it does not fit in one prompt.
        Returns new texts and records. Cue ids and timestamps are not changed.
        """
        self._set_japanese_readings(cues, spoken_language, target_language)
        self.chinese_marks_removed = chinese_marks_removed
        self.document = document
        self.name_parts = _linked_name_parts(document) if self.japanese_readings else []
        self.view = _doc_view(document, include_readings=self.japanese_readings)
        guarded: dict[int, str] = {}
        replies: dict[int, dict[str, Any]] = {}
        problems: list[str] = []
        windows_read = 0

        batches = SubtitleBatches(self.llm, self.window_size, self.context_size,
                                  optional=True, unavailable=self.unavailable)
        for rows, g, r, problem in batches.read(cues, self._review_messages):
            self.unavailable = batches.unavailable
            windows_read += 1
            if g is None:
                problems.append(problem or "no reply")
                for c in rows:
                    guarded[c["id"]] = c["text"]
            else:
                guarded.update(g)
                replies.update(r)
            if progress:
                progress(len(guarded) / len(cues))
        texts = {c["id"]: c["text"] for c in cues}
        records = []
        unresolved = [c["id"] for c in cues if c["id"] not in replies]
        for c in cues:
            new_text = guarded[c["id"]]
            old_text = c["text"]
            if new_text == old_text:
                continue
            if _changed_known_number(c, new_text):
                records.append(_number_flag(c))
                continue
            if flag := _name_expansion_flag(c, new_text, self.name_parts):
                records.append(flag)
                continue
            reason = str((replies.get(c["id"]) or {}).get("reason") or "")
            # A researched name or term that the review writes in must be close in reading,
            # or clearly present in the source of this cue.
            blocked = None
            for item in self._entries_named_in(new_text):
                forms = self._entry_forms(item)
                if any(normalize(f) and normalize(f) in normalize(old_text) for f in forms):
                    continue
                if any(self._reading_close(old_text, f) for f in forms) or self._source_clearly_has(c, item):
                    continue
                blocked = item.get("entry")
                break
            if blocked:
                records.append({
                    "cue_id": c["id"], "kind": "grammar_flag", "original": old_text, "corrected": None,
                    "reason": (
                        "second review: kept the line, because the suggested researched name or term is not close in reading "
                        f"and is not clearly in the source of this line (model suggested: {new_text})"
                    ),
                    "support_entry": blocked,
                })
                continue
            texts[c["id"]] = new_text
            if flag := _polarity_flag(c, new_text):
                records.append(flag)
            records.append({
                "cue_id": c["id"], "kind": "grammar_change", "original": old_text, "corrected": new_text,
                "reason": "second review of the finished subtitle against the source text of the same cue" + (f": {reason}" if reason else ""),
                "support_entry": None,
            })

        return {
            "texts": texts, "records": records, "ran": windows_read > len(problems),
            "problem": "; ".join(dict.fromkeys(problems)) if problems else None, "windows": windows_read,
            "coverage": coverage(cues, unresolved),
        }

    def _check_messages(self, win, only_ids, candidates):
        target = win["cues"]
        if only_ids is not None:
            # Focused targets need their actual neighbours, not the next flagged line.
            win = {**win, "before": [], "after": []}
        payload = {
            "target_language": self.target_language,
            "support_document": window_support(self.view, win["before"] + target + win["after"],
                                               budget=win["support_budget"]),
        }
        def beside(c):
            item = {"id": c["id"], "text": c["text"]}
            if c.get("source_text"):
                item["source_text"] = c["source_text"]
                if hints := _review_hints(c["source_text"]):
                    item["questions"] = hints
            return item
        payload.update({
            "context_before": [beside(c) for c in win["before"]],
            "cues": [beside(c) for c in win["cues"]],
            "context_after": [beside(c) for c in win["after"]],
            "likely_name_mistakes": [
                {"cue_id": c["id"], **cand}
                for c in win["cues"] for cand in candidates.get(c["id"], [])
            ],
        })
        system = SYSTEM + self._language_guidance()
        if only_ids is not None:
            payload["recheck_only_cue_ids"] = [c["id"] for c in target]
            for c in payload["cues"]:
                i = self.positions[c["id"]]
                c["before"] = [beside(x) for x in self.all_cues[max(0, i - win["radius"]):i]]
                c["after"] = [beside(x) for x in self.all_cues[i+1:i+1+win["radius"]]]
            system += (
                " This is a focused review. Selected cues can be far apart. Use only each cue's before and "
                "after as its context. Check for missing meaning, repeated words, and incorrect numbers. "
                "Return exactly the requested IDs in recheck_only_cue_ids, never the context."
            )
        return [
            {"role": "system", "content": (CHINESE_MARKS_NOTE + system) if self.chinese_marks_removed else system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]

    def _apply_window(
        self, target, guarded, replies, problem, candidates, forms, jp_forms,
        texts, records, rejected,
    ):
        if replies is None:
            rejected.append({"cue_ids": [c["id"] for c in target], "reason": problem})
            for c in target:
                texts[c["id"]] = c["text"]
                records.append({
                    "cue_id": c["id"], "kind": "grammar_flag", "original": None, "corrected": None,
                    "reason": f"review unavailable: {problem}" if self.unavailable else f"review incomplete: {problem}",
                    "support_entry": None,
                })
            return
        for c in target:
            new_text, recs = self._enforce(
                c, guarded[c["id"]], replies[c["id"]], forms, candidates.get(c["id"], []), jp_forms,
            )
            if _changed_known_number(c, new_text):
                texts[c["id"]] = c["text"]
                records.append(_number_flag(c))
            elif flag := _name_expansion_flag(c, new_text, self.name_parts):
                texts[c["id"]] = c["text"]
                records.append(flag)
            else:
                texts[c["id"]] = new_text
                records.extend(recs)
                if flag := _polarity_flag(c, new_text):
                    records.append(flag)



    def _enforce(self, cue, guarded_text, reply, forms, cue_candidates, jp_forms=None):
        cue_id = cue["id"]
        original = cue["text"]
        records: list[dict[str, Any]] = []
        model_flags = reply.get("flags") or []
        if not isinstance(model_flags, list):
            model_flags = [model_flags]
        model_changes = reply.get("changes") or []
        reasons = {}
        for ch in model_changes if isinstance(model_changes, list) else []:
            if isinstance(ch, dict) and ch.get("original"):
                reasons[str(ch["original"]).casefold()] = str(ch.get("reason") or "")

        if guarded_text == original:
            final = original
        elif self._resolves_translation_risk(cue, guarded_text):
            final = guarded_text
            records.append({
                "cue_id": cue_id, "kind": "grammar_change", "original": original, "corrected": final,
                "reason": "bilingual review resolved a mismatch with the source of this cue", "support_entry": None,
            })
        else:
            final, records = self._apply_rules(
                cue_id, original, guarded_text, forms, cue_candidates, reasons,
                researched=self._researched_forms(forms), cue=cue,
            )

        if final == original:
            final, records = self._apply_listed_research_changes(
                cue, final, model_changes, records,
            )
        final, records = self._use_language_form_of_labels(cue, final, records)

        normalized_flags = []
        for fl in model_flags:
            if isinstance(fl, str):
                fl = {"reason": fl}
            if isinstance(fl, dict):
                normalized_flags.append(fl)

        if self.japanese_readings and self.target_language in (None, "none", "ja") and jp_forms and has_japanese(original):
            final, records, corrected_names = self._apply_japanese_names(
                cue_id, original, final, guarded_text, normalized_flags, records, jp_forms,
            )
        else:
            corrected_names = set()

        for fl in normalized_flags:
            flagged = str(fl.get("original") or "")
            if flagged and any(name and name in flagged for name in corrected_names):
                continue
            records.append({
                "cue_id": cue_id, "kind": "grammar_flag",
                "original": fl.get("original"), "corrected": None,
                "reason": str(fl.get("reason") or "flagged by the grammar and logic check"),
                "support_entry": None,
            })
        return final, records

    def _resolves_translation_risk(self, cue, proposal):
        """Spelling similarity alone cannot judge a translated phrase with reversed meaning."""
        source = cue.get("source_text")
        old = cue["text"]
        if not source or not self.target_language or self.target_language == "none" or source == old:
            return False
        issues = meaning_risks(source, old, self.target_language)
        if not issues or meaning_risks(source, proposal, self.target_language):
            return False
        if not normalize(proposal) or len(proposal) > 2 * max(8, len(old)):
            return False
        if self._drops_honorific(old, proposal) or self._replaces_spoken_source_name(cue, old, proposal):
            return False
        for entry in self._entries_named_in(old):
            if not any(form in proposal for form in self._entry_forms(entry)):
                return False
        return all(self._source_clearly_has(cue, entry) for entry in self._entries_named_in(proposal))

    def _language_form(self, suggested, cue):
        """Map a researched entry the model named to the form this subtitle should use."""
        suggested_n = normalize(suggested)
        if not suggested_n:
            return None, None
        translated_cue = self.target_language not in (None, "none") and bool(cue.get("source_text"))
        for item in self.view.get("entries", []):
            names = [item.get("name"), item.get("alias"), item.get("entry"), item.get("translated")]
            names += [p.get("translated") for p in item.get("translated_parts") or []]
            names += [p.get("source") for p in item.get("translated_parts") or []]
            if not any(normalize(n or "") == suggested_n or (n and suggested_n == normalize(str(n).split("(")[0])) for n in names if n):
                # also match the English label inside the entry
                if not any(suggested_n and suggested_n in normalize(n or "") and len(suggested_n) >= 3 for n in names if n):
                    continue
            if translated_cue:
                if not item.get("translated"):
                    return None, None
                return item["translated"], item.get("entry")
            alias = item.get("alias") or ""
            if getattr(self, "japanese_readings", True):
                if alias and has_japanese(alias):
                    return alias, item.get("entry")
                if item.get("name") and has_japanese(item.get("name")):
                    return item["name"], item.get("entry")
            return item.get("name"), item.get("entry")
        return None, None

    def _apply_listed_research_changes(self, cue, final, model_changes, records):
        """Apply a researched replacement the model listed, even if it left the cue text unchanged."""
        if not isinstance(model_changes, list):
            return final, records
        for ch in model_changes:
            if not isinstance(ch, dict):
                continue
            old = str(ch.get("original") or "").strip()
            suggested = str(ch.get("corrected") or "").strip()
            if not old or not suggested or old == suggested or not _contains_word(final, old):
                continue
            form, entry = self._language_form(suggested, cue)
            if not form:
                # A listed ordinary correction that the model did not write into the cue text.
                if _contains_word(final, old) and len(old) <= 8 and len(suggested) <= 8 and suggested not in old:
                    candidate = final.replace(old, suggested, 1)
                    if (
                        self._accept_researched_or_local(final, candidate, []) == "corrected a transcribed word that does not make sense with the neighbouring lines"
                        and not self._replaces_spoken_source_name(cue, final, candidate)
                    ):
                        final = candidate
                        records.append({
                            "cue_id": cue["id"], "kind": "grammar_change", "original": old, "corrected": suggested,
                            "reason": "corrected a transcribed word that does not make sense with the neighbouring lines",
                            "support_entry": None,
                        })
                continue
            if form == old:
                continue
            if form == final:
                continue
            if not self.researched_replacement_allowed(cue, old, form):
                records.append({
                    "cue_id": cue["id"], "kind": "grammar_flag", "original": old, "corrected": None,
                    "reason": (
                        "kept and flagged: a researched name or term may replace a word only when the reading is close, "
                        f"or the source on that line is clearly that name or term (model suggested: {form})"
                    ),
                    "support_entry": entry,
                })
                continue
            candidate = final.replace(old, form, 1)
            if self._drops_honorific(final, candidate):
                continue
            final = candidate
            records.append({
                "cue_id": cue["id"], "kind": "grammar_change", "original": old, "corrected": form,
                "reason": "replaced a misheard name or term with the researched form, using the nearby lines and the support document",
                "support_entry": entry,
            })
        return final, records


    def _use_language_form_of_labels(self, cue, final, records):
        """When a researched English label was written into the subtitle, use the form for this subtitle language."""
        if self.target_language not in (None, "none", "ja"):
            return final, records
        for item in self.view.get("entries", []):
            label = str(item.get("name") or "").strip()
            if not label or has_japanese(label) or not re.search(r"[A-Za-z]", label):
                continue
            alias = str(item.get("alias") or "")
            want = alias if self.japanese_readings and alias and has_japanese(alias) else ""
            if not want or want == label:
                continue
            pattern = re.compile(r"(?<![A-Za-z])" + re.escape(label) + r"(?![A-Za-z])")
            if pattern.search(final or ""):
                final = pattern.sub(want, final)
                records.append({
                    "cue_id": cue["id"], "kind": "grammar_change", "original": label, "corrected": want,
                    "reason": "used the researched form for this subtitle language instead of the English label",
                    "support_entry": item.get("entry"),
                })
        return final, records


    def _drops_honorific(self, before, after):
        """Do not replace an addressed name and its honorific with the full researched name."""
        honorifics = ("小姐", "先生", "女士", "太太", "さん", "君", "くん", "ちゃん")
        if not any(h in (before or "") for h in honorifics):
            return False
        if any(h in (after or "") for h in honorifics):
            return False
        for item in self.view.get("entries", []):
            full = str(item.get("translated") or "")
            if full and full in (after or "") and full not in (before or ""):
                return True
        return False


    def _apply_japanese_names(self, cue_id, original, final, model_text, model_flags, records, jp_forms):
        """Correct Japanese names by reading, using only spellings from the support document."""
        corrected: set[str] = set()
        spans = find_japanese_name_spans(final)
        model_pointed = bool(model_text and model_text != original) or any(
            str(fl.get("original") or "").strip() or str(fl.get("reason") or "").strip()
            for fl in model_flags
            if "not valid JSON" not in str(fl.get("reason") or "") and "timing guard" not in str(fl.get("reason") or "")
        )
        if not spans and not model_pointed:
            return final, records, corrected

        flagged_phrases = []
        for fl in model_flags:
            reason = str(fl.get("reason") or "")
            if "not valid JSON" in reason or "timing guard" in reason:
                continue
            flagged_phrases.append(str(fl.get("original") or ""))
            flagged_phrases.append(reason)
        cue_flagged = bool(flagged_phrases)

        suggested_forms = []
        if model_text and model_text != original:
            hit = contained_support_form(model_text, jp_forms)
            if hit:
                suggested_forms.append(hit)
            for f in jp_forms:
                if len(f["form"]) >= 2 and f["form"] in model_text and f not in suggested_forms:
                    suggested_forms.append(f)

        replacements = []
        for span in spans:
            name = span["text"]
            if any(f["form"] == name for f in jp_forms):
                continue
            match = best_support_match(name, jp_forms, threshold=NEAR_THRESHOLD)
            if not match:
                continue
            exact = match["score"] >= 0.999
            model_named = any(match["form"] == f["form"] or match["form"] in f["form"] or f["form"] in match["form"] for f in suggested_forms)
            flagged_here = cue_flagged and (
                not any(flagged_phrases)
                or any(phrase and (name in phrase or strip_name_affixes(phrase) == name or phrase in name) for phrase in flagged_phrases)
            )
            apply = False
            reason = ""
            if exact and (model_named or flagged_here):
                apply = True
                reason = "replaced with the support document spelling because the Japanese reading is the same"
            elif model_named and match["score"] >= NEAR_THRESHOLD:
                apply = True
                reason = "replaced with the support document spelling because the Japanese reading is close"
            elif flagged_here and span["marked"] and match["score"] >= NEAR_THRESHOLD and final == original:
                apply = True
                reason = "replaced with the support document spelling because the flagged name is close in reading"
            # A kana spelling of a support name that is itself written with kana
            # (ルリコ for るり子) is already an acceptable spelling. Do not change script
            # unless the support spelling is kanji, as with オムロ -> 尾室.
            if apply and _kana_only(name) and not _kanji_only(match["form"]) and exact:
                apply = False
            if not apply:
                continue
            replacements.append((span["start"], span["end"], name, match, reason))

        if not replacements and model_pointed:
            final, records, corrected = self._apply_pointed_japanese_names(
                cue_id, final, model_text, model_flags, records, jp_forms, corrected,
            )
            return final, records, corrected

        if not replacements:
            return final, records, corrected

        for start, end, name, match, reason in sorted(replacements, key=lambda item: item[0], reverse=True):
            final = final[:start] + match["form"] + final[end:]
            corrected.add(name)
            records.append({
                "cue_id": cue_id, "kind": "grammar_change", "original": name, "corrected": match["form"],
                "reason": reason, "support_entry": match["entry"],
            })

        # Drop an earlier rejection of the same name, now that the support spelling was applied.
        kept = []
        for rec in records:
            if rec.get("kind") == "grammar_flag" and rec.get("cue_id") == cue_id:
                blob = str(rec.get("original") or "") + " " + str(rec.get("reason") or "")
                if any(name in blob for name in corrected):
                    continue
            kept.append(rec)
        return final, kept, corrected


    def _apply_pointed_japanese_names(self, cue_id, final, model_text, model_flags, records, jp_forms, corrected):
        """Use a name the model pointed out, and keep it only if it is close in reading to a support spelling."""
        import difflib
        proposals: list[str] = []
        if model_text and model_text != final:
            sm = difflib.SequenceMatcher(a=final, b=model_text, autojunk=False)
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag == "equal":
                    continue
                old = final[i1:i2].strip()
                new = model_text[j1:j2]
                if old:
                    proposals.append(old)
                hit = contained_support_form(new, jp_forms)
                if hit and old:
                    proposals.append(old)
        for fl in model_flags:
            phrase = str(fl.get("original") or "").strip()
            if phrase:
                proposals.append(phrase)
        for phrase in proposals:
            name = strip_name_affixes(phrase)
            if not name or name not in final:
                # the pointed phrase may include surrounding words; try the Japanese run inside it
                continue
            if any(f["form"] == name for f in jp_forms):
                continue
            match = best_support_match(name, jp_forms, threshold=NEAR_THRESHOLD)
            if not match:
                continue
            if _kana_only(name) and not _kanji_only(match["form"]) and match["score"] >= 0.999:
                continue
            final = final.replace(name, match["form"], 1)
            corrected.add(name)
            records.append({
                "cue_id": cue_id, "kind": "grammar_change", "original": name, "corrected": match["form"],
                "reason": "replaced with the support document spelling because the model pointed out a name that is close in reading",
                "support_entry": match["entry"],
            })
        return final, records, corrected

    def _researched_forms(self, forms):
        """Researched spellings, original-language forms, and official translated forms."""
        out = []
        seen = set()
        for f in forms:
            key = normalize(f["form"])
            if key and key not in seen:
                seen.add(key)
                out.append(f["form"])
        for item in self.view.get("entries", []):
            for value in [item.get("translated")] + [p.get("translated") for p in item.get("translated_parts") or []]:
                key = normalize(value or "")
                if key and key not in seen:
                    seen.add(key)
                    out.append(value)
        return out

    def _entry_forms(self, item):
        forms = [item.get("name"), item.get("alias"), item.get("translated")]
        for part in item.get("translated_parts") or []:
            forms += [part.get("translated"), part.get("source")]
        return [str(f) for f in forms if f]

    def _entries_named_in(self, piece):
        """Researched entries whose spelling, original form, or translated form is inside piece."""
        piece_n = normalize(piece or "")
        hits = []
        if not piece_n:
            return hits
        for item in self.view.get("entries", []):
            for f in self._entry_forms(item):
                fn = normalize(f)
                if fn and len(fn) >= 2 and fn in piece_n:
                    hits.append(item)
                    break
        return hits

    def _reading_close(self, a, b):
        """Close in spelling or sound, or close in Japanese reading when Japanese is involved."""
        from .japanese import reading_similarity, subtitle_reading
        if not a or not b:
            return False
        if closeness(a, b) >= 0.6:
            return True
        if not getattr(self, "japanese_readings", True):
            return False
        ra, rb = subtitle_reading(a), subtitle_reading(b)
        return bool(ra and rb and reading_similarity(ra, rb) >= NEAR_THRESHOLD)

    def _source_clearly_has(self, cue, item):
        """The source-language text of this cue contains the researched name or term itself."""
        source = normalize((cue or {}).get("source_text") or "")
        if not source:
            # No separate source: the cue is in the spoken language, so its own text is the source.
            source = normalize((cue or {}).get("text") or "") if not (cue or {}).get("source_text") else ""
        if not source:
            return False
        forms = [item.get("alias"), item.get("name")]
        for part in item.get("translated_parts") or []:
            forms.append(part.get("source"))
        for f in forms:
            if not f:
                continue
            for piece in [str(f)] + str(f).split():
                pn = normalize(piece)
                if pn and len(pn) >= 2 and pn in source:
                    return True
        return False

    def researched_replacement_allowed(self, cue, old_piece, new_piece):
        """A researched name or term may replace a word only when the reading is close,
        or the source text on that line is clearly that name or term."""
        old_piece = (old_piece or "").strip()
        new_piece = (new_piece or "").strip()
        entries = [e for e in self._entries_named_in(new_piece) if not any(
            normalize(f) and normalize(f) in normalize(old_piece) for f in self._entry_forms(e)
        )]
        if not entries:
            return self._reading_close(old_piece, new_piece) or not self._entries_named_in(new_piece)
        if self._reading_close(old_piece, new_piece):
            return True
        for item in entries:
            if any(self._reading_close(old_piece, f) for f in self._entry_forms(item)):
                return True
            if self._source_clearly_has(cue, item):
                return True
        return False

    def _accept_researched_or_local(self, original, new_text, researched):
        """Allow a researched name or term, or a small local correction of a wrong word."""
        a = normalize(original)
        b = normalize(new_text)
        if not a or not b or a == b:
            return None
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        changed_old = []
        changed_new = []
        equal = 0
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                equal += i2 - i1
                continue
            changed_old.append(a[i1:i2])
            changed_new.append(b[j1:j2])
        if not changed_new and not changed_old:
            return None
        new_piece = "".join(changed_new)
        old_piece = "".join(changed_old)
        researched_norm = [normalize(x) for x in researched if normalize(x)]
        def is_researched(piece):
            piece = piece.strip()
            if not piece:
                return False
            for form in researched_norm:
                if piece == form or (len(form) >= 2 and form in piece and len(piece) - len(form) <= 2):
                    return True
            return False
        if is_researched(new_piece) and old_piece:
            return "replaced a misheard name or term with the researched form, using the nearby lines and the support document"
        # A local correction keeps most of the cue and changes only a short span.
        kept = equal / max(len(a), len(b))
        if kept >= 0.5 and len(old_piece) <= 8 and len(new_piece) <= 8 and (old_piece or new_piece):
            return "corrected a transcribed word that does not make sense with the neighbouring lines"
        return None


    def _apply_rules(self, cue_id, original, new_text, forms, cue_candidates, reasons, researched=None, cue=None):
        """Compare word by word. Name-like replacements must come from the support document and be close."""
        o_tokens = WORD.findall(original.replace("\n", " \n "))
        n_tokens = WORD.findall(new_text.replace("\n", " \n "))
        o_words = [t for t in o_tokens]
        sm = difflib.SequenceMatcher(a=[_core(t).casefold() for t in o_words], b=[_core(t).casefold() for t in n_tokens], autojunk=False)
        out = list(o_words)
        records: list[dict[str, Any]] = []
        replacements: list[tuple[int, int, list[str]]] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            old = " ".join(t for t in o_words[i1:i2] if t != "\n")
            new = " ".join(t for t in n_tokens[j1:j2] if t != "\n")
            decision = self._decide(old, new, forms, cue_candidates)
            if decision["allow"] and self._rewrites_cjk_span(old, new):
                decision = {
                    "allow": False,
                    "reason": "kept and flagged: the suggested text replaces words that are not close to the spoken words",
                }
            if not decision["allow"] and "not close" in decision.get("reason", "") or (
                not decision["allow"] and "rewrites" in decision.get("reason", "")
            ) or (decision["allow"] is False and self._rewrites_cjk_span(old, new)):
                accepted = self._accept_researched_or_local(original, new_text, researched or [])
                if accepted and self._drops_honorific(original, new_text):
                    accepted = None
                if accepted and accepted.startswith("replaced a misheard name or term") and not self.researched_replacement_allowed(
                    cue if cue is not None else {"text": original}, old or original, new or new_text
                ):
                    accepted = None
                    decision = {
                        "allow": False,
                        "reason": "kept and flagged: a researched name or term may replace a word only when the reading is close, or the source on that line is clearly that name or term",
                    }
                if accepted and not (old_form_kept(old, forms)):
                    decision = {"allow": True, "reason": accepted}
                if (
                    decision.get("allow")
                    and accepted == "corrected a transcribed word that does not make sense with the neighbouring lines"
                    and self._replaces_spoken_source_name(cue, original, new_text)
                ):
                    decision = {
                        "allow": False,
                        "reason": "kept and flagged: the suggested text replaces a name that the source of this line says",
                    }
            reason = reasons.get(old.casefold(), "")
            if decision["allow"]:
                applied = decision.get("replacement") or new
                applied_tokens = applied.split() if decision.get("replacement") else [t for t in n_tokens[j1:j2]]
                replacements.append((i1, i2, applied_tokens))
                if old or applied:
                    records.append({
                        "cue_id": cue_id, "kind": "grammar_change", "original": old, "corrected": applied,
                        "reason": decision["reason"] if decision.get("replacement") else (reason or decision["reason"]),
                        "support_entry": decision.get("support_entry"),
                    })
            else:
                records.append({
                    "cue_id": cue_id, "kind": "grammar_flag", "original": old, "corrected": None,
                    "reason": decision["reason"] + (f" (model suggested: {new})" if new else ""),
                    "support_entry": decision.get("support_entry"),
                })
        # apply from the end so indexes stay valid; keep newline tokens that were inside the replaced span
        for i1, i2, new_toks in reversed(replacements):
            span = out[i1:i2]
            kept_breaks = [t for t in span if t == "\n"]
            new_clean = [t for t in new_toks if t != "\n"]
            # keep punctuation attached to the old span edges
            if span and new_clean:
                first_old = next((t for t in span if t != "\n"), "")
                last_old = next((t for t in reversed(span) if t != "\n"), "")
                lead = first_old[: len(first_old) - len(first_old.lstrip("\"'“‘(["))]
                trail_m = re.search(r"[.,!?;:\"'”’)\]…]+$", last_old)
                trail = trail_m.group(0) if trail_m else ""
                if lead and not new_clean[0].startswith(lead):
                    new_clean[0] = lead + new_clean[0]
                if trail and not new_clean[-1].endswith(trail):
                    new_clean[-1] = new_clean[-1] + trail
            if kept_breaks and new_clean:
                # keep a line break that fell inside the replaced span, after the first new word
                new_clean = [new_clean[0], "\n"] + new_clean[1:] if len(new_clean) > 1 else new_clean + ["\n"]
            out[i1:i2] = new_clean
        final = _join_tokens(out)
        # line structure must match the original
        if final.count("\n") != original.count("\n"):
            from .timing import restore_line_breaks
            final = restore_line_breaks(original, final)
        return final, records



    def _replaces_spoken_source_name(self, cue, old_piece, new_piece) -> bool:
        """Do not replace a kanji name that is written in the source of this same cue."""
        if not cue:
            return False
        source = str(cue.get("source_text") or "")
        if not source:
            return False
        a = old_piece or ""
        b = new_piece or ""
        if not a or not b or a == b:
            return False
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            left = i1
            right = max(i2, i1 + 1)
            while left > 0 and _kanji_only(a[left - 1]):
                left -= 1
            while right < len(a) and _kanji_only(a[right]):
                right += 1
            for x in range(left, right):
                for y in range(x + 2, right + 1):
                    old = a[x:y]
                    if old not in source or not _kanji_only(old):
                        continue
                    # Map the same offsets onto the replacement text.
                    nx = j1 + (x - i1)
                    ny = j2 + (y - i2)
                    if nx < 0 or ny > len(b) or ny <= nx:
                        continue
                    new = b[nx:ny]
                    if not new or new == old or new in source:
                        continue
                    if _kanji_only(new):
                        return True
        return False

    def _rewrites_cjk_span(self, old: str, new: str) -> bool:
        """Reject a Japanese or Chinese rewrite hidden inside one unspaced cue."""
        cjk = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
        if not (cjk.search(old or "") or cjk.search(new or "")):
            return False
        a = normalize(old)
        b = normalize(new)
        if not a or not b or a == b:
            return False
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            old_span = a[i1:i2]
            new_span = b[j1:j2]
            if len(old_span) < 2 and len(new_span) < 2:
                continue
            if not old_span or not new_span:
                if max(len(old_span), len(new_span)) >= 2:
                    return True
                continue
            if spelling_similarity(old_span, new_span) < 0.45:
                return True
        return False

    def _decide(self, old, new, forms, cue_candidates):
        old_c, new_c = _core(old), _core(new)
        form_by_norm = {}
        for f in forms:
            form_by_norm.setdefault(normalize(f["form"]), f)
        new_form = form_by_norm.get(normalize(new_c)) if new_c else None
        old_form = form_by_norm.get(normalize(old_c)) if old_c else None
        name_like = bool(old_c[:1].isupper()) or bool(new_c[:1].isupper())
        old_norm = normalize(old_c)
        candidate_hit = bool(old_norm) and any(
            old_norm == normalize(c["text"]) or old_norm in {normalize(t) for t in c["text"].split()}
            for c in cue_candidates
        )

        if old_form and normalize(old_c) != normalize(new_c):
            return {"allow": False, "reason": "kept: the original already matches a support document entry", "support_entry": old_form["entry"]}
        if new_form:
            if not old_c:
                return {"allow": False, "reason": "kept: inserting a support name that was not in the subtitle"}
            score = closeness(old_c, new_form["form"])
            if score >= 0.6:
                return {"allow": True, "reason": "replaced with the support document spelling", "support_entry": new_form["entry"]}
            better = self._closer_support_form(old_c, forms)
            if better and normalize(better["form"]) != normalize(new_form["form"]):
                return {
                    "allow": True,
                    "replacement": better["form"],
                    "reason": "replaced with the closer support document spelling",
                    "support_entry": better["entry"],
                }
            return {"allow": False, "reason": "kept and flagged: the replacement is not close in sound or spelling", "support_entry": new_form["entry"]}
        if candidate_hit:
            return {"allow": False, "reason": "kept and flagged: likely name mistake, and the correction is not in the support document"}
        if name_like and not forms:
            # research skipped: no correct spelling to insert for a name
            if old_c and new_c and similarity(old_c, new_c) >= 0.6 and old_c[:1].isupper() and new_c[:1].isupper():
                return {"allow": False, "reason": "kept and flagged: suspicious name, research was skipped so there is no correct spelling to insert"}
        if name_like and forms and old_c[:1].isupper() and new_c[:1].isupper() and normalize(old_c) != normalize(new_c):
            # Changing one capitalised word into another that is not in the document is a name guess.
            return {"allow": False, "reason": "kept and flagged: the corrected name is not in the support document"}
        # A rewrite that no longer resembles the spoken words is a paraphrase, not a correction.
        if old_c and new_c and spelling_similarity(old_c, new_c) < 0.58 and len(normalize(old_c)) >= 4:
            return {"allow": False, "reason": "kept and flagged: the suggested text rewrites the spoken words instead of correcting a clear error"}
        return {"allow": True, "reason": "grammar or logic correction"}

    def _closer_support_form(self, old_c, forms):
        """Best support spelling that is close to the original word, if it is clearly the best one."""
        ranked = []
        seen = set()
        for f in forms:
            key = normalize(f["form"])
            if not key or key in seen or key == normalize(old_c):
                continue
            seen.add(key)
            ranked.append((closeness(old_c, f["form"]), f))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < 0.6:
            return None
        if len(ranked) > 1 and ranked[1][0] >= 0.6 and ranked[0][0] - ranked[1][0] < 0.08:
            return None
        return ranked[0][1]


def _kana_only(text: str) -> bool:
    text = text or ""
    return bool(text) and all("\u3040" <= ch <= "\u30ff" or ch == "ー" for ch in text)


def _kanji_only(text: str) -> bool:
    text = (text or "").replace(" ", "")
    return bool(text) and all("\u3400" <= ch <= "\u9fff" or ch == "々" for ch in text)


def _join_tokens(tokens: list[str]) -> str:
    lines: list[list[str]] = [[]]
    for t in tokens:
        if t == "\n":
            lines.append([])
        else:
            lines[-1].append(t)
    return "\n".join(" ".join(l) for l in lines)


def _doc_view(document, include_readings=True):
    if not document or document.get("status") != "saved":
        return {"status": "skipped", "note": "No support document. Flag suspicious names; do not replace them."}
    from .support_apply import support_view
    return support_view(document, include_readings=include_readings)


def old_form_kept(old, forms):
    """Do not override a decision that kept a word already matching the support document."""
    old_c = _core(old)
    return any(normalize(f["form"]) == normalize(old_c) for f in forms if old_c)


def _contains_word(text: str, piece: str) -> bool:
    """True when piece occurs in text, as a whole word when it is written with spaces."""
    if not piece or piece not in (text or ""):
        return False
    if re.search(r"[A-Za-z]", piece):
        return re.search(r"(?<![A-Za-z])" + re.escape(piece) + r"(?![A-Za-z])", text) is not None
    return True
