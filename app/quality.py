"""Final validation shared by all review modes, performed on both tracks."""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import math

from .grammar import meaning_risks
from .segmentation import Policy, width
from .subtitle_monitor import assign_cue_ids, clean_punctuation
from .translate import _contains, spelling_checks


def source_span(cue):
    """The source range is half-open. Edits map character offsets, never new word times."""
    original = cue.get("original_text") or cue.get("text") or ""
    corrected = cue.get("corrected_text") or original
    span = {"cue_id": cue["id"], "word_start": cue["word_start"], "word_end": cue["word_end"]}
    if original != corrected:
        diff = SequenceMatcher(None, original, corrected, autojunk=False)
        span["source_changes"] = [
            {"original": [a, b], "corrected": [c, d]}
            for action, a, b, c, d in diff.get_opcodes()
            if action != "equal"
        ]
    if cue.get("translated_text"):
        span["translation_alignment"] = "phrase"
    return span


def flatten_generated(text):
    """Remove generated formatting only. Editor drafts never pass through here."""
    return " ".join(text.split())


def _append(issues, cue, reason, track="both"):
    issues.append(
        {"cue_id": cue["id"], "start": cue["start"], "end": cue["end"], "track": track, "reason": reason}
    )


def _spelling_resolved(cue, source, form):
    if not _contains(cue["text"], form):
        return False
    if "_translation_parts" not in cue:
        return True
    matches = [text for raw, corrected, text in cue["_translation_parts"]
               if _contains(raw, source) or _contains(corrected, source)]
    return bool(matches) and all(_contains(text, form) for text in matches)


def finish_cues(cues, words, *, translated, clean_marks, duration, policy: Policy, target,
                flags=(), embedded=False, document=None):
    """Use measured speech spans or imported subtitle intervals as the timing source.

    A translated phrase can reorder words. When it grows beyond the available
    width keep its timing intact and mark it for review instead of guessing a
    translated word boundary. Only the source planner can divide a passage.
    The optional translation reflow may already have joined two such spans.
    Original text that now needs a second display row still receives a warning.
    """
    issues = []
    end_ms = math.floor(duration * 1000 + 1e-6)
    starts = [round(c["start"] * 1000) for c in cues]
    ends = [round(c["end"] * 1000) for c in cues]
    if not cues or end_ms <= 0:
        raise ValueError("No timed speech could be recovered from the audio")
    for i, c in enumerate(cues):
        a = max(0, starts[i])
        stop = min(end_ms, starts[i + 1]) if i + 1 < len(cues) else end_ms
        b = min(stop, ends[i])
        if b <= a and not embedded:
            # Recover a measured end only when there is room before the next entry.
            hits = words[c["word_start"] : c["word_end"]]
            b = min(stop, round(max((w["end"] for w in hits), default=0) * 1000))
        if b <= a:
            raise ValueError(f"Cannot assign a valid interval to subtitle {c['id']}")
        c["start"], c["end"] = a / 1000, b / 1000
        track = "translated_text" if translated else "corrected_text"
        text = flatten_generated(c.get("text") or "")
        if not text:
            text = flatten_generated(c.get(track) or c["original_text"])
            _append(issues, c, "Missing model output. Check the restored text.")
        if clean_marks:
            text = clean_punctuation(text)[0] or text
        c["text"] = c[track] = text
        c["corrected_text"] = flatten_generated(c.get("corrected_text") or c["original_text"])
        if not text or not c["corrected_text"]:
            raise ValueError(f"Subtitle {c['id']} has no displayable text")

    assigned = assign_cue_ids(words, cues)
    by_id = {c["id"]: c for c in cues}
    counts = Counter()
    unassigned = 0
    timing_issues = set()
    misplaced = estimated = restored = 0
    for w in assigned:
        c = by_id.get(w["cue_id"])
        if c is None:
            unassigned += 1
            continue
        counts[c["id"]] += 1
        if (
            w["end"] <= w["start"]
            or w["start"] >= c["end"]
            or w["end"] <= c["start"]
            or w["start"] < c["start"] - 0.001
            or w["end"] > c["end"] + 0.001
        ):
            timing_issues.add(c["id"])
            misplaced += 1
        if w.get("timing") == "estimated":
            estimated += 1
            timing_issues.add(c["id"])
        if w.get("timing") == "restored":
            restored += 1
    wide = fast = 0
    for c in cues:
        elapsed = round(c["end"] - c["start"], 3)
        if not embedded and not counts[c["id"]]:
            _append(issues, c, "No aligned speech tokens")
        elif c["id"] in timing_issues:
            _append(issues, c, "Check estimated or misaligned speech times")
        if elapsed < policy.minimum:
            _append(issues, c, "Brief subtitle")
        if elapsed > policy.seconds + 0.001:
            _append(issues, c, "Long subtitle interval" if embedded else "Long speech interval")
        for key in ["corrected_text", "translated_text"] if translated else ["corrected_text"]:
            t = c[key]
            label = "translated" if key == "translated_text" else "original"
            if width(t) > policy.width:
                wide += 1
                _append(issues, c, "May wrap on screen", label)
            if len(t) / elapsed > policy.cps:
                fast += 1
                _append(issues, c, "Reading speed above limit", label)
        if translated:
            messages = {
                "numbers": "Check numbers against the source subtitle" if embedded else "Check numbers against speech",
                "source script": "Check Japanese wording in Chinese translation",
                "negation": "Check whether the translation changes a negative statement",
            }
            for risk in sorted(meaning_risks(c["corrected_text"], c["text"], target)):
                _append(issues, c, messages[risk], "translated")

    # Display checks above supersede warnings on intermediate drafts. Preserve
    # uncertainty about the meaning, even when every model has replied.
    expected = spelling_checks(document) if translated else {}
    resolved = []
    corrected = set()
    seen = set()
    for flag in flags:
        c = by_id.get(flag.get("cue_id"))
        if not c:
            continue
        if flag.get("kind") == "grammar_change":
            replacement = flag.get("corrected")
            if replacement and replacement != flag.get("original") and replacement in c["text"]:
                corrected.add(c["id"])
            continue
        if flag.get("kind") not in {"grammar_flag", "translation_flag"}:
            continue
        reason = flag.get("reason") or "Check this phrase against the speech"
        if reason.startswith(("translated line is too long", "translated line reads too fast")):
            continue
        key = c["id"], reason, flag.get("support_entry")
        if key in seen:
            continue
        seen.add(key)
        form = expected.get((flag.get("support_entry"), reason))
        # Keep the historical flag in diagnostics but drop it from the queue
        # only when the final line demonstrably contains its required spelling.
        if form and flag["kind"] == "translation_flag" and _spelling_resolved(c, flag["support_entry"], form):
            corrected.add(c["id"])
            _append(resolved, c, reason[:240], "translated")
            continue
        track = "translated" if translated and not reason.startswith("Check speech · ") else "original"
        _append(issues, c, reason[:240], track)

    checks = [
        {
            "check": "punctuation",
            "applied": clean_marks,
            "control_action": "applied display punctuation policy"
            if clean_marks
            else "kept original punctuation",
        },
        {
            "check": "one_line_display_width",
            "signal": {"one_line_width": policy.width, "cues_checked": len(cues), "overwide_tracks": wide},
            "control_action": "checked both delivered tracks",
        },
        {
            "check": "reading_speed_and_line_length",
            "signal": {
                "too_long": wide,
                "too_fast": fast,
                "max_chars_per_second": policy.cps,
                "max_line_chars": policy.width,
            },
            "control_action": "checked reading speed including short speech",
        },
        {
            "check": "broken_timing",
            "after": {"empty": 0, "no_duration": 0, "overlap": 0},
            "control_action": "validated ordered subtitle intervals against media duration",
        },
        {
            "check": "final_coverage",
            "signal": {
                "words": len(assigned),
                "timing_source": "embedded" if embedded else "speech",
                "unassigned": unassigned,
                "misplaced": misplaced,
                "estimated": estimated,
                "restored": restored,
                "minimum_seconds": policy.minimum,
                "duration": duration,
            },
            "issues": issues,
            "resolved": resolved,
            "corrected_ids": sorted(corrected),
            "after": len(issues) + unassigned,
            "control_action": f"{len(issues) + unassigned} remaining subtitle warnings",
        },
    ]
    return checks
