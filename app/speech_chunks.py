"""Job-local speech checkpoints and chunk seam handling."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import cancellation
from .cues import words_from_text


_LOG = logging.getLogger(__name__)
_CACHE_SCHEMA = 1


def checkpoint_id(
    wav: Path, endpoint: str, health: dict, language: str | None, chunk_seconds: float,
    *, audio_preprocessing: bool = True,
) -> str | None:
    """Reusing a job folder must not mix recordings, languages or speech models."""
    if not health.get("model") or not health.get("aligner") or health.get("reachable") is False:
        return None
    configuration = (
        _CACHE_SCHEMA,
        endpoint,
        language,
        chunk_seconds,
        health["model"],
        health["aligner"],
        health.get("revision"),
        health.get("dtype"),
        health.get("device"),
    )
    # Keep existing checkpoints for the default setting. Even with the same
    # waveform, opt-out jobs must not reuse the optional recovery passes.
    if not audio_preprocessing:
        configuration += ("standard_audio",)
    digest = hashlib.sha256(json.dumps(configuration, ensure_ascii=False).encode())
    with wav.open("rb") as data:
        for block in iter(lambda: data.read(1024 * 1024), b""):
            cancellation.check()
            digest.update(block)
    return digest.hexdigest()


def load_chunk(path: Path, key: list) -> dict | None:
    if not key[0]:
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(record, dict) and record.get("key") == key:
            result = record.get("response")
            if isinstance(result, dict) and isinstance(result.get("words"), list) and result["words"]:
                return result
    except (OSError, ValueError):
        pass
    return None


def save_chunk(path: Path, key: list, result: dict) -> None:
    # Empty/untimed responses should be eligible for a real retry.
    if not key[0] or not result.get("words"):
        return
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp.write_text(
            json.dumps({"key": key, "response": result}, allow_nan=False, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    except (OSError, ValueError):
        _LOG.warning("Unable to save speech chunk checkpoint")


def timed_words(result: dict, chunk: int, start: float, end: float) -> list[dict[str, Any]]:
    """Keep measured times in the chunk. Fall back to explicitly estimated times if unusable."""
    text = str(result.get("text") or "").strip()
    words = []
    try:
        for item in result.get("words") or ():
            token = item.get("text")
            if not isinstance(token, str) or not token.strip():
                raise ValueError("empty timed token")
            a, b = float(item["start"]), float(item["end"])
            if not math.isfinite(a) or not math.isfinite(b):
                raise ValueError("invalid timestamp")
            a, b = max(0.0, a), min(end - start, b)
            if a >= b or (words and a < words[-1]["start"]):
                raise ValueError("invalid token order or duration")
            origin = item.get("timing", "measured")
            if origin not in ("measured", "restored", "estimated"):
                origin = "estimated"
            words.append({"text": token, "start": a, "end": b, "timing": origin})
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        if not text:
            raise ValueError("Invalid timestamps without a transcript") from None
        words.clear()
    if not words and text:
        words = [{**w, "timing": "estimated"} for w in words_from_text(text, end - start)]
    for word in words:
        word.update(chunk=chunk, start=word["start"] + start, end=min(end, word["end"] + start))
    return words


def _key(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


_REPEAT = re.compile(r"(.{1,12}?)\1{7,}")
_PUNCTUATION_LOOP = re.compile(r"([^\w\s]{1,8}?)\1{15,}")


def clean_punctuation(text: str) -> str:
    """A decoder can repeat a pair of delimiters as well as a single symbol."""
    return re.sub(
        r"[^\w\s]{16,}",
        lambda m: "…" if _PUNCTUATION_LOOP.search(m[0]) else m[0],
        text,
    )


@dataclass(frozen=True)
class Suspect:
    first: int
    stop: int
    reason: str
    prefix: str = ""
    suffix: str = ""
    decoder_loop: bool = False


def _saturated(words: list[dict], repeats: int, letters: int) -> bool:
    """Require both excessive repetition and implausibly dense alignment.

    A chant with separately timed words can have a long identical transcript.
    A saturated decoder forces the aligner to pack tokens into consecutive
    minimum-duration frames, even across long passages without that speech.
    """
    if repeats < 24 or letters < 64:
        return False
    duration = words[-1]["end"] - words[0]["start"]
    if duration <= 1.5 or (len(words) == 1 and letters >= 8 * duration):
        return True
    dense = sum(b["start"] - a["start"] <= 0.125 for a, b in zip(words, words[1:]))
    return letters >= 4 * duration and dense >= 0.5 * len(words)


def collapsed_context(words: list[dict], spans: list[Suspect]) -> bool:
    """A large loop can push even genuine neighbouring words onto tiny frames."""
    if len(spans) != 1 or not spans[0].decoder_loop:
        return False
    span = spans[0]
    if span.prefix or span.suffix or span.stop - span.first < max(100, 0.7 * len(words)):
        return False
    for side in (words[: span.first], words[span.stop :]):
        if not side:
            continue
        if len(side) < 4 or sum(w["end"] - w["start"] <= 0.125 for w in side) < 0.8 * len(side):
            return False
    return True


def context_recovered(side: list[dict], recovered: list[dict]) -> bool:
    """The original occurrence may have been forced far from the real voice."""
    if not side or not recovered:
        return False
    if recovered[0]["start"] < side[-1]["end"] and recovered[-1]["end"] > side[0]["start"]:
        return True
    original = _key("".join(w["text"] for w in side))
    replacement = _key("".join(w["text"] for w in recovered))
    return bool(original) and original in replacement


def suspect_spans(words: list[dict]) -> list[Suspect]:
    """Find degenerate output across token boundaries without dropping repeated speech."""
    values = [_key(w["text"]) for w in words]
    offsets = []
    count = 0
    for value in values:
        offsets.append(count)
        count += len(value)
    owners = [index for index, value in enumerate(values) for _ in value]
    spans = []
    for match in _REPEAT.finditer("".join(values)):
        if len(match[0]) < 24:
            continue
        first, last = owners[match.start()], owners[match.end() - 1]
        if spans and first < spans[-1].stop:
            # A restored token may contain adjacent loops with different
            # motifs. The next loop is not a genuine suffix to preserve.
            previous = spans[-1]
            if (
                previous.decoder_loop
                and previous.stop == first + 1
                and match.start() == offsets[first] + len(values[first]) - len(previous.suffix)
            ):
                suffix = values[last][match.end() - offsets[last] :]
                spans[-1] = Suspect(previous.first, last + 1, previous.reason, previous.prefix, suffix, True)
            continue
        # Preserve genuine text sharing a token with a decoder loop.
        prefix = values[first][: match.start() - offsets[first]]
        suffix = values[last][match.end() - offsets[last] :]
        run = words[first : last + 1]
        if (
            len(run) >= 8
            and all(w.get("timing") == "measured" for w in run)
            and all(b["start"] - a["start"] >= 0.25 for a, b in zip(run, run[1:]))
        ):
            # Separately spoken words such as a chant are not evidence of a decoder failure.
            continue
        severe = _saturated(run, len(match[0]) // len(match[1]), len(match[0]))
        # Decoders sometimes change the repeating unit mid-loop. Join only
        # dense variants of the same tiny alphabet, never intervening dialogue.
        if spans and spans[-1].decoder_loop and not (prefix or spans[-1].suffix):
            previous = spans[-1]
            alphabet = set("".join(values[previous.first : previous.stop]))
            bridge = "".join(values[previous.stop : first])
            if (
                len(alphabet) <= 6
                and len(bridge) <= 96
                and set(bridge + match[1]) <= alphabet
                and words[first]["start"] - words[previous.stop - 1]["end"] <= 0.25 * len(bridge) + 0.5
                and words[last]["end"] - words[first]["start"] <= 0.25 * len(match[0])
            ):
                spans.pop()
                first, prefix = previous.first, previous.prefix
                severe = True
        spans.append(Suspect(first, last + 1, "repeated speech", prefix, suffix, severe))
    looping = {i for span in spans for i in range(span.first, span.stop)}
    spans.extend(
        Suspect(i, i + 1, "extended word")
        for i, w in enumerate(words)
        if i not in looping and w["end"] - w["start"] >= 4 and len(values[i]) >= 12
    )
    return sorted(spans, key=lambda span: span.first)


def loop_prefix(span: Suspect, original: list[dict]) -> dict | None:
    """Keep an authentic word when a decoder loop consumes a single short token's tail."""
    word = original[0]
    if (
        len(original) != 1
        or not span.prefix
        or span.suffix
        or word["end"] - word["start"] > 1.5
        or len(span.prefix) > 32
    ):
        return None
    for i in range(1, min(len(word["text"]), 128)):
        if _key(word["text"][:i]) == span.prefix and _key(word["text"][i]):
            return dict(word, text=word["text"][:i], timing="restored")
    return None


def _source_edges(text: str) -> dict[int, int]:
    """Map matching offsets to raw slices, keeping punctuation and combining marks intact."""
    edges = {0: 0}
    count = 0
    i = 0
    while i < len(text):
        begin = i
        i += 1
        while i < len(text) and unicodedata.combining(text[i]):
            i += 1
        letters = _key(text[begin:i])
        if letters:
            if count:
                edges[count] = begin
            count += len(letters)
    edges[count] = len(text)
    return edges


def realign_extended_word(original: dict, replacement: list[dict]) -> list[dict] | None:
    """Recover credible subword times without importing text from a second recognition.

    Only whole measured tokens inside unambiguous matching runs may give us
    exact boundaries. A missed phrase keeps the interval between that evidence
    and the original edges and is marked as estimated. No character interpolation.
    """
    text = original["text"]
    start, end = original["start"], original["end"]
    if len(text) > 4096 or not math.isfinite(start) or not math.isfinite(end) or end - start < 4:
        return None
    source = _key(text)
    if not 12 <= len(source) <= 1024:
        return None
    edges = _source_edges(text)
    if max(edges) != len(source):
        return None

    # Bound both matching dimensions. A broken suffix must not prevent use of
    # valid measured words from earlier audio windows.
    heard = ""
    tokens = []
    for word in replacement[:1024]:
        if len(word["text"]) > 4096:
            break
        value = _key(word["text"])
        if not value:
            continue
        if len(heard) + len(value) > 2048:
            break
        a, b = word["start"], word["end"]
        if word.get("timing") != "measured" or not start <= a < b <= end or (b - a >= 4 and len(value) >= 12):
            heard += "\0"
            continue
        tokens.append((len(heard), len(heard) + len(value), a, b))
        heard += value
    if not tokens:
        return None
    # Mask decoder loops before matching, including loops spanning many tokens.
    heard = _REPEAT.sub(lambda match: "\0" * len(match[0]), heard)
    matched = {}
    for block in SequenceMatcher(None, source, heard, autojunk=False).get_matching_blocks():
        if block.size < 3:
            continue
        part = source[block.a : block.a + block.size]
        if source.find(part) != source.rfind(part) or heard.find(part) != heard.rfind(part):
            continue
        for i in range(block.size):
            matched[block.b + i] = block.a + i

    result = []
    offset, previous = 0, start
    anchors = covered = 0

    def append_gap(stop, until):
        if stop > offset:
            result.append(
                dict(
                    original,
                    text=text[edges[offset] : edges[stop]],
                    start=previous,
                    end=until,
                    timing="estimated",
                )
            )

    for left, right, a, b in tokens:
        pos = matched.get(left)
        if pos is None or a < previous:
            continue
        stop = pos + right - left
        if (
            pos not in edges
            or stop not in edges
            or any(matched.get(i) != pos + i - left for i in range(left, right))
        ):
            continue
        # Leave room for unresolved speech. If there is no available gap, keep
        # this word with the uncertain text instead of manufacturing a time.
        if (pos > offset and a - previous < 0.001) or (stop < len(source) and end - b < 0.001):
            continue
        if (not pos and a > start + 0.2 * (end - start)) or (
            stop == len(source) and b < end - 0.2 * (end - start)
        ):
            continue
        append_gap(pos, a)
        result.append(dict(original, text=text[edges[pos] : edges[stop]], start=a, end=b, timing="measured"))
        anchors += 1
        covered += stop - pos
        offset, previous = stop, b
    if anchors < 2 or covered < 0.4 * len(source):
        return None
    append_gap(len(source), end)
    return result


def repair_windows(
    start: float, end: float, segments: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Divide a suspect region at actual pauses. Keep enough context for the recognizer."""
    pauses = [(left[1] + right[0]) / 2 for left, right in zip(segments, segments[1:])]
    intervals = [(start, end)]
    while len(intervals) < 6:
        options = []
        for i, (a, b) in enumerate(intervals):
            if b - a < 9:
                continue
            for gap in pauses:
                if a + 3 <= gap <= b - 3:
                    options.append((a - b, abs((a + b) / 2 - gap), i, gap))
        if not options:
            break
        _, _, i, cut = min(options)
        a, b = intervals[i]
        intervals[i : i + 1] = [(a, cut), (cut, b)]
    return intervals


def loop_windows(
    start: float, end: float, regions: list[tuple[float, float]], budget: int
) -> list[tuple[float, float]]:
    """Avoid replaying a whole failed decode, even over continuous music.

    Seek a quiet point near each target cut. Unlike ordinary word realignment,
    which needs a genuine pause, catastrophic loops still need short recuts
    when there is no silence at all.
    """
    if budget <= 0 or end - start < 0.4:
        return []
    count = min(budget, math.ceil((end - start) / 11))
    pauses = [(a[1] + b[0]) / 2 for a, b in zip(regions, regions[1:])]
    edges = [start]
    for i in range(1, count):
        target = start + (end - start) * i / count
        near = [gap for gap in pauses if abs(target - gap) <= 2]
        edges.append(min(near, default=target, key=lambda x: abs(x - target)))
    edges.append(end)
    return list(zip(edges, edges[1:]))


def uncovered_speech(
    words: list[dict], start: float, end: float, regions: list[tuple[float, float]] | None
) -> list[tuple[int, float, float]]:
    """Locate substantial voice islands well inside a gap in the first pass.

    Energy alone is insufficient. Without a voice detector we never invoke
    additional recognition merely because a film has a long quiet passage.
    """
    if not regions:
        return []
    if not words:
        # A single name can be the only utterance in a minute. Isolating just
        # a syllable removes too much recognition context. Group nearby voices,
        # then limit the padding so neighbouring requests cannot overlap.
        clusters = []
        for a, b in regions:
            if b <= a:
                continue
            if clusters and a - clusters[-1][1] <= 3 and b - clusters[-1][0] <= 6:
                a = clusters.pop()[0]
            clusters.append((a, b))
        cuts = []
        for i, (a, b) in enumerate(clusters):
            left = (clusters[i - 1][1] + a) / 2 if i else start
            right = (b + clusters[i + 1][0]) / 2 if i + 1 < len(clusters) else end
            first, last = max(left, a - 6), min(right, b + 6)
            # Do not make an identical request for a short, already empty clip.
            if first - start + end - last >= 0.4 or last - first > 18:
                cuts.append((0, first, last))
        return cuts
    missing = []
    for index in range(len(words) + 1):
        a = words[index - 1]["end"] if index else start
        b = words[index]["start"] if index < len(words) else end
        if b - a < 5:
            continue
        for left, right in regions:
            if left < a + (0.4 if index else 0) or right > b - (0.4 if index < len(words) else 0):
                continue
            if right - left < 1.2:
                continue
            first, last = max(a, left - 0.35), min(b, right + 0.35)
            if missing and missing[-1][0] == index and first - missing[-1][2] <= 1.5:
                first = missing.pop()[1]
            missing.append((index, first, last))
    return missing


def voice_supported(words: list[dict], regions: list[tuple[float, float]]) -> bool:
    """Require measured speech near the voice that triggered a padded retry."""
    anchor = False
    for word in words:
        # A single word stretching across the entire padded window does not
        # establish a reliable timestamp just because it covers the voice.
        nearby = [(a, b) for a, b in regions if a - 1.5 <= word["start"] and word["end"] <= b + 1.5]
        if not nearby:
            return False
        overlap = any(a - 0.25 <= word["end"] and word["start"] <= b + 0.25 for a, b in nearby)
        if word["timing"] == "measured" and overlap and _key(word["text"]):
            anchor = True
    return anchor


def usable_retry(words: list[dict]) -> bool:
    """Accept small spelling restorations alongside independently timed speech."""
    if not words or suspect_spans(words):
        return False
    if any(a["end"] > b["start"] + 0.001 for a, b in zip(words, words[1:])):
        return False
    measured = 0
    for word in words:
        text = word["text"]
        if clean_punctuation(text) != text:
            return False
        if word["timing"] == "measured":
            measured += 1
        elif word["timing"] != "restored" or len(_key(text)) > 6:
            return False
    text = _key("".join(w["text"] for w in words))
    return bool(text) and measured * 2 >= len(words) and not _REPEAT.search(text)


def loop_edges(span: Suspect, original: list[dict]) -> list[dict]:
    """Preserve nonrepeated speech attached to a failed loop's edge tokens."""
    result = []
    for word, keep, leading in ((original[0], span.prefix, True), (original[-1], span.suffix, False)):
        if not keep:
            continue
        text = word["text"]
        edges = _source_edges(text)
        cut = len(keep) if leading else len(_key(text)) - len(keep)
        if cut not in edges:
            continue
        value = text[: edges[cut]] if leading else text[edges[cut] :]
        if word is original[0] and result:
            result[0]["text"] += value
        else:
            result.append(dict(word, text=value, timing="restored"))
    return result


def trustworthy_repair(
    span: Suspect, original: list[dict], replacement: list[dict], prefix: dict | None
) -> bool:
    """Reject guesses, incomplete retranscriptions and newly generated repetitions."""
    if not replacement or any(w["timing"] != "measured" for w in replacement):
        return False
    if any(a["end"] > b["start"] + 0.001 for a, b in zip(replacement, replacement[1:])):
        return False
    if suspect_spans(replacement):
        return False
    new = _key("".join(w["text"] for w in replacement))
    if not new or (not prefix and not new.startswith(span.prefix)) or not new.endswith(span.suffix):
        return False
    if span.reason == "repeated speech":
        # The spelling of a decoder loop is not a trustworthy reference. A
        # shorter loop or a single surviving prefix is not a recovery either.
        required = (0 if prefix else len(span.prefix)) + len(span.suffix)
        return len(new) > required and not _REPEAT.search(new)
    old = _key("".join(w["text"] for w in original))
    length = original[-1]["end"] - original[0]["start"]
    if (
        len(replacement) < 2
        or replacement[0]["start"] > original[0]["start"] + 0.2 * length
        or replacement[-1]["end"] < original[-1]["end"] - 0.2 * length
    ):
        return False
    if re.findall(r"\d+", old) != re.findall(r"\d+", new) or max(len(old), len(new)) > 1024:
        return False
    agreed = sum(m.size for m in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks())
    return agreed >= 0.8 * max(len(old), len(new))


def stitch(words: list[dict], incoming: list[dict], boundary: float) -> bool:
    """Remove context copied from the previous chunk. Return True for an uncertain seam.

    Only the right chunk has extra audio, before its nominal start. Reconcile
    transcripts in that interval only. Repeated words at distinct times survive.
    """
    if not words or not incoming or incoming[0]["start"] >= boundary:
        words.extend(incoming)
        return False
    # Find an anchor with matching spelling and substantial time overlap.
    for j, right in enumerate(incoming):
        if right["start"] >= boundary:
            break
        if right["timing"] == "estimated":
            break
        value = _key(right["text"])
        for i in range(len(words) - 1, -1, -1):
            left = words[i]
            if left["end"] <= right["start"]:
                break
            if not value or _key(left["text"]) != value:
                continue
            overlap = min(left["end"], right["end"]) - max(left["start"], right["start"])
            if overlap >= 0.5 * min(left["end"] - left["start"], right["end"] - right["start"]):
                # The right transcript sees the continuation after the cut. When
                # it covers the same suffix, keep its complete spelling and time.
                if i == len(words) - 1 or (
                    right["end"] <= words[i + 1]["start"]
                    and [_key(w["text"]) for w in words[i + 1 :]]
                    == [_key(w["text"]) for w in incoming[j + 1 :] if w["start"] < boundary]
                ):
                    words[i:] = incoming[j:]
                    return False

    # If the first model call stopped halfway through a word, the second
    # may supply the completed spelling across the same speech interval.
    fresh = [w for w in incoming if w["end"] > boundary]
    if fresh and fresh[0]["start"] < boundary:
        first, last = fresh[0], words[-1]
        if first["start"] < last["end"] and first["timing"] != "estimated":
            old, new = _key(last["text"]), _key(first["text"])
            if old and new.startswith(old) and first["start"] >= last["start"]:
                words[-1:] = fresh
                return False
            # Uncertain crossings must not delete unique content or reverse time.
            first["start"] = boundary
            first["timing"] = "estimated"
    words.extend(fresh)
    return True
