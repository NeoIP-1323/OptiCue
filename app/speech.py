"""Chunked speech recognition using the configured local speech service."""

from __future__ import annotations

import bisect
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Protocol

import httpx

from . import cancellation
from .progress import note_retry
from .audio import AudioError, cut_chunk, plan_chunks, speech_segments, wav_duration
from .dialogue import speech_regions
from .languages import SPEECH_LANGUAGE_NAMES, normalize_spoken, speech_language_name
from .speech_chunks import (
    checkpoint_id,
    clean_punctuation,
    collapsed_context,
    context_recovered,
    load_chunk,
    loop_edges,
    loop_prefix,
    loop_windows,
    repair_windows,
    save_chunk,
    stitch,
    suspect_spans,
    timed_words,
    trustworthy_repair,
    uncovered_speech,
    usable_retry,
    voice_supported,
)


class SpeechError(RuntimeError):
    pass


class SpeechClient(Protocol):
    def transcribe(
        self, wav: Path, work_dir: Path, progress: Callable[[float], None] | None = None,
        language: str | None = None, *, audio_preprocessing: bool = True,
    ) -> dict[str, Any]:
        """Return {'language': str|None, 'words': [{'text','start','end'}], 'duration': float}."""
        ...

    def release(self) -> bool | None: ...


def speech_hints(health: dict[str, Any]) -> list[str] | None:
    """None means an older or unavailable service, not an empty set of capabilities."""
    declared = health.get("speech_hints")
    if not isinstance(declared, list) or any(not isinstance(c, str) for c in declared):
        return None
    codes = {normalize_spoken(c) for c in declared}
    # The two output scripts use the same Mandarin hint for recognition.
    if "zh" in codes:
        codes.update({"zh-Hans", "zh-Hant"})
    return sorted(codes.intersection(SPEECH_LANGUAGE_NAMES))


class HttpSpeechClient:
    def __init__(
        self, base_url: str, timeout: float = 1800.0, chunk_seconds: float = 60.0, language: str = ""
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.chunk_seconds = chunk_seconds
        self.language = language

    def _post_chunk(self, path: Path, language: str | None = None) -> dict[str, Any]:
        # transcribe resolves the configured fallback before checking capabilities.
        data = {"language": language} if language else {}
        # Retry a refused connection or unavailable service once. A read timeout
        # may leave a GPU request in flight, so do not enqueue a second copy.
        for attempt in range(2):
            if attempt:
                note_retry()
            try:
                with path.open("rb") as fh:
                    r = cancellation.request(
                        "POST",
                        f"{self.base_url}/transcribe",
                        files={"audio": (path.name, fh, "audio/wav")},
                        data=data,
                        timeout=self.timeout,
                    )
            except httpx.HTTPError as exc:
                if not attempt and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    cancellation.sleep(1)
                    continue
                raise SpeechError(f"cannot reach the speech server at {self.base_url}: {exc}") from exc
            if not attempt and r.status_code in (429, 502, 503):
                wait = getattr(r, "headers", {}).get("retry-after", "1")
                if wait.isdecimal() and len(wait) <= 2 and int(wait) <= 10:
                    cancellation.sleep(int(wait))
                    continue
            if r.status_code != 200:
                raise SpeechError(f"speech server returned {r.status_code}: {r.text[:300]}")
            try:
                result = r.json()
            except ValueError as exc:
                raise SpeechError("Speech service returned malformed JSON") from exc
            if not isinstance(result, dict) or not ("words" in result or "text" in result):
                raise SpeechError("Speech service response is missing the transcript")
            return result
        raise SpeechError("Speech service unavailable")

    def _retry_window(self, wav, work_dir, idx, start, stop, identity, requested, entry):
        cache = work_dir / "speech-checkpoints" / f"repair_{idx}_{start:.3f}_{stop:.3f}.json"
        key = [identity, start, stop]
        response = load_chunk(cache, key)
        checkpoint = None
        if response is None:
            with TemporaryDirectory(dir=work_dir) as tmp:
                piece = cut_chunk(wav, start, stop, Path(tmp) / "repair.wav")
                entry["requests"] += 1
                note_retry()
                response = self._post_chunk(piece, requested)
            checkpoint = (cache, key, response)
        else:
            entry["reused"] += 1
        part = timed_words(response, idx, start, stop)
        return _attach_punctuation(part, str(response.get("text") or "")), checkpoint

    def _recover_windows(
        self, wav, work_dir, idx, identity, requested, windows, entry, warnings, regions=None,
        request_limit=0,
    ):
        """A failure in one region must not throw away speech recovered in another."""
        recovered = []
        gaps = []
        for start, stop in windows:
            try:
                part, checkpoint = self._retry_window(
                    wav, work_dir, idx, start, stop, identity, requested, entry
                )
                # A long lead-in can pin the first token to time zero even
                # though the rest of the utterance lands on the detected voice.
                # Ask for fresh timing with less padding. Never slide words by hand.
                if (regions and len(windows) == 1 and entry["requests"] < request_limit
                        and part and not voice_supported(part, regions)
                        and any(voice_supported([w], regions) for w in part)):
                    islands = [(a, b) for a, b in regions if start <= a < b <= stop]
                    if len(islands) == 1:
                        a, b = islands[0]
                        left, right = max(start, a - 2), min(stop, b + 2)
                        if stop - start - (right - left) >= 1:
                            entry["timing_recut"] = [left, right]
                            part, checkpoint = self._retry_window(
                                wav, work_dir, idx, left, right, identity, requested, entry
                            )
                if not part:
                    issue = "empty"
                elif not usable_retry(part) or (recovered and not usable_retry(recovered + part)):
                    issue = "unreliable transcript or timing"
                elif regions is not None and not voice_supported(part, regions):
                    issue = "outside detected voice"
                else:
                    recovered.extend(part)
                    if checkpoint:
                        save_chunk(*checkpoint)
                    continue
            except (SpeechError, ValueError, AudioError, OSError) as exc:
                issue = type(exc).__name__
            entry.setdefault("retry_issues", []).append(issue)
            gaps.append((start, stop))
        if not windows:
            gaps.append((entry["start"], entry["end"]))
        entry["recovered"] = bool(recovered) and not gaps
        entry["recovered_words"] = len(recovered)
        if gaps:
            entry["unresolved"] = gaps
            intervals = ", ".join(f"{a:.3f}–{b:.3f}s" for a, b in gaps)
            warnings.append(f"Chunk {idx + 1}: check gaps after {entry['reason']} at {intervals}")
        return recovered

    def _repair_chunk(
        self, wav, work_dir, words, spans, segments, idx, offset, end, identity, requested, repairs, warnings,
        regions=None,
    ):
        """Retry only anomalous audio, on both initial recognition and checkpoint replay."""
        remaining = 6
        repaired = []
        cursor = 0
        full_retry = collapsed_context(words, spans)
        for span in spans:
            repaired.extend(words[cursor : span.first])
            original = words[span.first : span.stop]
            cursor = span.stop
            prefix = loop_prefix(span, original)
            first, last = original[0]["start"], original[-1]["end"]
            # Share the available quiet context without crossing a neighbouring word.
            left = (words[span.first - 1]["end"] + first) / 2 if span.first else offset
            right = (words[span.stop]["start"] + last) / 2 if span.stop < len(words) else end
            a = prefix["end"] if prefix else max(left, first - 0.35)
            b = min(right, last + 0.35)
            if span.reason == "repeated speech" and span.stop == len(words):
                # A loop can exhaust the decoder before the audio runs out.
                b = end
            entry = {
                "reason": span.reason,
                "start": first,
                "end": b,
                "requests": 0,
                "reused": 0,
                "recovered": False,
            }
            repairs.append(entry)
            if span.decoder_loop:
                # The first pass can assign plausible-looking timestamps to
                # hundreds of fabricated words. Even an unsuccessful recut
                # must not pass those on as measured speech to translation.
                edges = loop_edges(span, original)
                if span.first:
                    a = max(a, words[span.first - 1]["end"])
                if span.stop < len(words):
                    b = min(b, words[span.stop]["start"])
                if span.prefix and edges:
                    repaired.append(edges[0])
                    a = edges[0]["end"]
                if span.suffix and edges:
                    b = min(b, edges[-1]["start"])
                if full_retry:
                    a, b = offset, end
                    entry.update(start=a, end=b, collapsed_context=True)
                entry["suppressed_loop"] = True
                windows = loop_windows(a, b, regions or segments, remaining)
                recovered = self._recover_windows(
                    wav, work_dir, idx, identity, requested, windows, entry, warnings
                )
                if full_retry and recovered:
                    # An exhausted alignment can squeeze several sentences into
                    # the first few seconds. Prefer fresh times in the recut,
                    # retaining neighbours where the outside recuts failed.
                    if context_recovered(repaired, recovered):
                        repaired.clear()
                    if context_recovered(words[cursor:], recovered):
                        cursor = len(words)
                repaired.extend(recovered)
                remaining -= entry["requests"]
                if span.suffix and edges and not (span.prefix and len(edges) == 1):
                    repaired.append(edges[-1])
                continue
            windows = repair_windows(a, b, segments)
            candidate, pending = [], []
            empty_windows = 0
            if b - a >= 0.4 and len(windows) <= remaining and left <= first and right >= last:
                for start, stop in windows:
                    try:
                        part, checkpoint = self._retry_window(
                            wav, work_dir, idx, start, stop, identity, requested, entry
                        )
                        if checkpoint:
                            pending.append(checkpoint)
                        if not part:
                            if span.reason == "repeated speech":
                                # Other parts of this decoder loop may contain real speech.
                                empty_windows += 1
                                continue
                            break
                        if any(w["timing"] != "measured" for w in part):
                            break
                        candidate.extend(part)
                    except (SpeechError, ValueError, AudioError, OSError):
                        # A failed optional repair never discards the initial transcript.
                        break
                else:
                    if trustworthy_repair(span, original, candidate, prefix):
                        if prefix:
                            repaired.append(prefix)
                        repaired.extend(candidate)
                        entry["recovered"] = True
                        if empty_windows:
                            entry["empty_windows"] = empty_windows
                            warnings.append(
                                f"Chunk {idx + 1}: check gaps in recovered audio at {a:.3f}–{b:.3f}s"
                            )
                        for cache, key, response in pending:
                            save_chunk(cache, key, response)
                        remaining -= entry["requests"]
                        continue
            remaining -= entry["requests"]
            if span.reason == "extended word" and len(original) == 1 and candidate:
                from .speech_chunks import realign_extended_word

                aligned = realign_extended_word(original[0], candidate)
                if aligned:
                    repaired.extend(aligned)
                    entry["realigned"] = True
                    entry["recovered"] = all(w["timing"] == "measured" for w in aligned)
                    if not entry["recovered"]:
                        warnings.append(f"Chunk {idx + 1}: partial alignment at {first:.3f}–{last:.3f}s")
                    continue
            if prefix and empty_windows == len(windows) and len(original[0]["text"]) > 100:
                # A huge repeated suffix attached to one short token cannot
                # have been said in its interval. The retry found no timed
                # words in the tail. Keep the original word and flag the gap.
                entry["removed_loop_tail"] = True
                repaired.append(prefix)
            else:
                repaired.extend(original)
            warnings.append(f"Chunk {idx + 1}: check {span.reason} at {first:.3f}–{b:.3f}s")
        repaired.extend(words[cursor:])
        return repaired

    def _recover_gaps(self, wav, work_dir, words, gaps, regions, idx, identity, requested, repairs, warnings):
        """Use the same bounded retry budget for detected but unaligned speech."""
        available = 6
        # Insert right-to-left so indices continue to refer to the original words.
        additions = []
        for index, a, b in gaps:
            entry = {
                "reason": "unrecognized voice",
                "start": a,
                "end": b,
                "requests": 0,
                "reused": 0,
            }
            repairs.append(entry)
            # Keep short islands and their context together in a single request.
            windows = [(a, b)] if available and b - a <= 18 else loop_windows(a, b, regions, available)
            part = self._recover_windows(
                wav, work_dir, idx, identity, requested, windows, entry, warnings, regions,
                request_limit=available,
            )
            available -= entry["requests"]
            if part:
                additions.append((index, part))
        for index, part in reversed(additions):
            words[index:index] = part

    def transcribe(
        self, wav, work_dir, progress=None, language=None, *, audio_preprocessing=True,
        voice_intervals: list[tuple[float, float]] | None = None,
    ):
        duration = wav_duration(wav)
        # Transcribe continuous chunks. Cutting each short silence-separated stretch
        # into its own request removes context, and quiet movie dialogue then comes
        # back as the wrong words. Silence is applied afterwards, only to split cues.
        weak: set[float] = set()
        pieces = plan_chunks(wav, self.chunk_seconds, weak_boundaries=weak)
        requested = (language or self.language or "").strip() or None
        health = self.health()
        hints = speech_hints(health)
        hint_ignored = bool(requested and hints is not None and normalize_spoken(requested) not in hints)
        if hint_ignored:
            requested = None
        model, aligner = health.get("model"), health.get("aligner")
        details = getattr(progress, "details", None)
        reused = 0

        def update_details(completed):
            if callable(details):
                details(
                    {
                        "model": model,
                        "aligner": aligner,
                        "chunks": len(pieces),
                        "completed_chunks": completed,
                        "reused_chunks": reused,
                        "hint_ignored": hint_ignored,
                    }
                )

        update_details(0)
        identity = checkpoint_id(
            wav, self.base_url, health, requested, self.chunk_seconds, audio_preprocessing=audio_preprocessing
        )
        segments = None
        repairs = []
        raw_regions = []
        warnings: list[str] = []
        languages: set[str] = set()
        words: list[dict[str, Any]] = []
        for idx, (start, end) in enumerate(pieces):
            # Only spend extra context on a seam with speech right up to the cut.
            overlap = min(0.8, self.chunk_seconds / 10)
            use_context = (
                start in weak
                and words
                and words[-1]["end"] > start - overlap
                and words[-1]["timing"] != "estimated"
            )
            offset = max(0.0, start - overlap) if use_context else start
            path = work_dir / "speech-checkpoints" / f"chunk_{idx:04d}.json"
            key = [identity, offset, end]
            piece = wav if len(pieces) == 1 else None
            res = load_chunk(path, key)
            if res is not None:
                try:
                    chunk_words = timed_words(res, idx, offset, end)
                    if not chunk_words or any(w["timing"] == "estimated" for w in chunk_words):
                        res = None
                except ValueError:
                    res = None
            if res is None:
                piece = (
                    wav
                    if len(pieces) == 1
                    else cut_chunk(wav, offset, end, work_dir / f"chunk_{idx:04d}.wav")
                )
                try:
                    res = self._post_chunk(piece, requested)
                    chunk_words = timed_words(res, idx, offset, end)
                except (ValueError, SpeechError) as exc:
                    raise SpeechError(f"Chunk {idx + 1} of {len(pieces)}: {exc}") from exc
                if any(w["timing"] == "estimated" for w in chunk_words):
                    warnings.append(f"Chunk {idx + 1}: word times estimated from text")
                elif chunk_words:
                    save_chunk(path, key, res)
            else:
                reused += 1
            model = model or res.get("model")
            aligner = aligner or res.get("aligner")
            if (
                not requested
                and res.get("language")
                and res.get("language_source") not in ("requested", "unknown")
            ):
                code = normalize_spoken(res["language"])
                languages.add(speech_language_name(code) or str(res["language"]))
            if requested and res.get("language_source") == "unknown":
                # Older adapters may report an ignored hint only in their response.
                hint_ignored = True
            if res.get("text") and chunk_words and chunk_words[0]["timing"] != "estimated":
                chunk_words = _attach_punctuation(chunk_words, str(res["text"]))
            # A decoder sometimes fills its remaining budget with one symbol.
            # Preserve the recognizer's evidence outside display text.
            for word in chunk_words:
                cleaned = clean_punctuation(word["text"])
                if cleaned != word["text"]:
                    raw_regions.append([word.copy()])
                    word.update(text=cleaned, timing="restored")
                    warnings.append(f"Chunk {idx + 1}: repeated punctuation at {word['start']:.3f}s")
            spans = suspect_spans(chunk_words)
            regions = None
            if audio_preprocessing and (
                any(s.decoder_loop for s in spans) or (not spans and _has_gap(chunk_words, offset, end))
            ):
                if voice_intervals is not None:
                    regions = _chunk_regions(voice_intervals, offset, end)
                else:
                    # Standalone callers may not have run the pipeline's preparation stage.
                    regions = _detect_regions(piece, wav, work_dir, offset, end)
            if spans:
                if collapsed_context(chunk_words, spans):
                    raw_regions.append([w.copy() for w in chunk_words])
                else:
                    raw_regions.extend([w.copy() for w in chunk_words[s.first : s.stop]] for s in spans)
                if audio_preprocessing:
                    if segments is None:
                        segments = speech_segments(wav)
                    chunk_words = self._repair_chunk(
                        wav, work_dir, chunk_words, spans, segments, idx, offset, end, identity,
                        requested, repairs, warnings, regions,
                    )
                else:
                    _guard_transcript(chunk_words, spans, idx, repairs, warnings)
            elif regions and (gaps := uncovered_speech(chunk_words, offset, end, regions)):
                self._recover_gaps(
                    wav, work_dir, chunk_words, gaps, regions, idx, identity, requested, repairs, warnings
                )
            if stitch(words, chunk_words, start):
                warnings.append(f"Chunk {idx + 1}: uncertain speech boundary at {start:.3f}s")
            update_details(idx + 1)
            if progress:
                progress((idx + 1) / len(pieces))
        if words:
            if segments is None:
                segments = speech_segments(wav)
            if len(segments) > 1:
                _assign_segments(words, segments)
        if hint_ignored:
            warnings.append("Speech recognition ran without the requested language hint.")
            requested = None
        detected = next(iter(languages)) if len(languages) == 1 else None
        inferred = _infer_script(words) if not requested and not languages else None
        source = (
            "requested"
            if requested
            else "mixed"
            if len(languages) > 1
            else "detected"
            if detected
            else "inferred"
            if inferred
            else "unknown"
        )
        return {
            "language": requested or detected,
            "_speech_key": identity,
            "language_source": source,
            "hint_ignored": hint_ignored,
            "detected_language": detected,
            "inferred_language": inferred,
            "detected_languages": sorted(languages),
            "model": model,
            "aligner": aligner,
            "chunks": len(pieces),
            "reused_chunks": reused,
            "warnings": warnings,
            "speech_repairs": repairs,
            "raw_regions": raw_regions,
            "words": words,
            "duration": duration,
        }

    def review_windows(self, wav, work_dir, result, progress):
        """Get bounded alternate readings while the same speech model is resident."""
        from .source_review import audio_windows
        windows = audio_windows(result["words"], result["duration"])
        requested = result.get("language") if result.get("language_source") == "requested" else None
        if not windows:
            return []
        key = result["_speech_key"] if "_speech_key" in result else checkpoint_id(
            wav, self.base_url, result, requested, self.chunk_seconds, audio_preprocessing=True
        )
        readings = []
        for index, (start, stop) in enumerate(windows):
            progress(index, len(windows))
            cache = work_dir / "speech-checkpoints" / f"repair_review_{index}.json"
            identity = [key, start, stop]
            try:
                data = load_chunk(cache, identity)
                if not data:
                    with TemporaryDirectory(dir=work_dir) as temp:
                        excerpt = cut_chunk(wav, start, stop, Path(temp)/"review.wav")
                        data = self._post_chunk(excerpt, requested)
                words = timed_words(data, index, start, stop)
                if usable_retry(words):
                    save_chunk(cache, identity, data)
                    readings.append(words)
            except (SpeechError, AudioError, ValueError, OSError):
                break
        return readings

    def release(self) -> bool:
        """Record whether the speech service acknowledged unloading its model."""
        try:
            if cancellation.requested():
                # Best effort after Stop, even if the model is still loading.
                response = httpx.post(f"{self.base_url}/release", timeout=1.0)
            else:
                response = cancellation.request("POST", f"{self.base_url}/release", timeout=60.0)
            return response.status_code == 200 and response.json().get("released") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def health(self, timeout: float = 5.0) -> dict[str, Any]:
        try:
            r = cancellation.request("GET", f"{self.base_url}/health", timeout=timeout)
            return {"reachable": r.status_code == 200, **(r.json() if r.status_code == 200 else {})}
        except Exception:
            return {"reachable": False}


_PUNCT = set("。、，,.！？!?…：:；;")


def _guard_transcript(words, spans, idx, repairs, warnings):
    """Flag uncertain timings and suppress only catastrophic loops without re-reading audio."""
    # Apply edits from right to left so span indices stay valid.
    for span in reversed(spans):
        original = words[span.first:span.stop]
        first, last = original[0]["start"], original[-1]["end"]
        warnings.append(f"Chunk {idx + 1}: check {span.reason} at {first:.3f}–{last:.3f}s")
        if span.decoder_loop:
            words[span.first:span.stop] = loop_edges(span, original)
            repairs.append({
                "reason": span.reason, "start": first, "end": last,
                "suppressed_loop": True, "requests": 0, "reused": 0,
                "recovered": False, "unresolved": [(first, last)],
            })


def _has_gap(words, start, end):
    previous = start
    for word in words:
        if word["start"] - previous >= 5:
            return True
        previous = word["end"]
    return end - previous >= 5


def _chunk_regions(intervals, offset, end):
    """Clip sorted full-recording intervals to this chunk, including its seam overlap."""
    first = bisect.bisect_right(intervals, offset, key=lambda pair: pair[1])
    stop = bisect.bisect_left(intervals, end, lo=first, key=lambda pair: pair[0])
    return [(max(start, offset), min(last, end)) for start, last in intervals[first:stop]]


def _detect_regions(piece, wav, work_dir, offset, end):
    """The detector works in chunk-local time, including any seam context."""
    try:
        if piece is None:
            # On checkpoint replay a previous temporary WAV may no longer
            # exist or belong to the same recording.
            with TemporaryDirectory(dir=work_dir) as tmp:
                regions = speech_regions(cut_chunk(wav, offset, end, Path(tmp) / "detect.wav"))
        else:
            regions = speech_regions(piece)
    except (AudioError, OSError, ValueError):
        return None
    if regions is None:
        return None
    return [(offset + a, min(end, offset + b)) for a, b in regions]


def _infer_script(words: list[dict[str, Any]]) -> str | None:
    """Script evidence is a hint. Shared Han and Latin writing cannot identify speech alone."""
    text = "".join(w["text"] for w in words)
    alphabetic = sum(c.isalpha() for c in text)
    signals = [
        ("Japanese", len(re.findall(r"[\u3041-\u3096\u30a1-\u30fa]", text))),
        ("Korean", len(re.findall(r"[\uac00-\ud7af]", text))),
    ]
    matches = [name for name, count in signals if count >= max(2, alphabetic * 0.1)]
    return matches[0] if len(matches) == 1 else None


def _attach_punctuation(words: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Copy sentence punctuation from the transcript onto the timed words.

    The aligner returns words without punctuation, so cue breaks otherwise depend
    only on timestamps, which can drift.
    """
    if not words or not text:
        return words
    out = [dict(w) for w in words]
    cursor = 0
    wi = 0
    while wi < len(out) and cursor < len(text):
        token = str(out[wi].get("text", "")).strip()
        if not token:
            wi += 1
            continue
        found = text.find(token, cursor)
        if found < 0:
            wi += 1
            continue
        between = text[cursor:found]
        marks = "".join(ch for ch in between if ch in _PUNCT)
        if marks and wi > 0:
            out[wi - 1]["text"] = str(out[wi - 1]["text"]) + marks
        cursor = found + len(token)
        wi += 1
    tail = "".join(ch for ch in text[cursor:] if ch in _PUNCT)
    if tail and out:
        out[-1]["text"] = str(out[-1]["text"]) + tail
    return out


def _assign_segments(words: list[dict[str, Any]], segments: list[tuple[float, float]]) -> None:
    """Tag each timed word with the silence-separated speech stretch it falls in."""
    if not segments:
        return
    # Halfway through each silence is the nearest-segment boundary. Preserve
    # measured speech edges rather than stretching an entry to ambient sound.
    boundaries = [(left[1] + right[0]) / 2 for left, right in zip(segments, segments[1:])]
    bounds: dict[int, tuple[float, float]] = {}
    for w in words:
        mid = (float(w["start"]) + float(w["end"])) / 2.0
        best = bisect.bisect_left(boundaries, mid)
        w["segment"] = best
        w["acoustic"] = True
        a, b = bounds.get(best, (w["start"], w["end"]))
        bounds[best] = min(a, w["start"]), max(b, w["end"])
    for w in words:
        w["segment_start"], w["segment_end"] = bounds[w["segment"]]
