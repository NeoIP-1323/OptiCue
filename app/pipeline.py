"""Background worker: runs the job stages in order, one job at a time."""

from __future__ import annotations

import json
import queue
import threading
import time
import math
import traceback
from contextlib import nullcontext
from copy import copy
from pathlib import Path
from typing import Any

from . import cancellation
from .agent import ResearchAgent, relevant_names
from .titles import title_queries
from .honorifics import check_honorifics
from .reflow import reflow_translations
from .audio import AudioError, extract_audio
from .cues import build_cues
from .db import Database
from .dialogue import speech_regions
from .file_validation import verified_exports
from .grammar import GrammarChecker, focused_review_ids
from .languages import LANGUAGES, chinese_conversion, normalize_spoken, same_language, speech_language_name
from .progress import WorkProgress, advance_work, note_retry, note_work, percent_for, plan_stages, stage_weights, track_work
from .embedded import EmbeddedError, extract_subtitles, probe_subtitles, selected_audio_track, selected_track
from .speech import HttpSpeechClient, SpeechError
from .support import skipped_document
from .subtitle_monitor import assign_cue_ids
from .quality import finish_cues, source_span
from .segmentation import Policy
from .checkpoints import Recovery, ResumableModel, atomic_text
from .research_pages import detect_video_language
from .translate import Translator, script_converter
from .spaced_numbers import correct_cues_spaced_numbers, join_spaced_digits


def research_excerpt(cues: list[dict[str, Any]]) -> str:
    """Sample across the whole video within the research writer's 800-character budget."""
    dialogue = list(dict.fromkeys(" ".join(c["text"].split()) for c in cues if c["text"].strip()))
    if not dialogue:
        return ""
    count = min(16, len(dialogue))
    indices = [round(i * (len(dialogue) - 1) / max(1, count - 1)) for i in range(count)]
    return "\n".join(dialogue[i][: 800 // count - 1] for i in indices)


def describe_research(document, log):
    outcome = log.get("research_outcome") or document.get("research_outcome")
    if document.get("status") != "saved":
        if outcome in {"unavailable", "limit", "ambiguous", "invalid_response"}:
            reason = {
                "unavailable": "Lookup unavailable",
                "limit": "Search budget exhausted",
                "ambiguous": "Multiple possible titles",
                "invalid_response": "Invalid research response",
            }
            return "Background skipped · " + reason[outcome]
        if log.get("disabled"):
            return None
        if log.get("limit_reached"):
            return "Background skipped · Search limit reached"
        if log.get("failed") or log.get("lookup_failed"):
            return "Background skipped · Lookup unavailable"
        return "Background skipped · No reliable title or matching source"
    origin = "Reused saved background" if log.get("reused_saved_lore") else "Background found"
    if outcome == "partial":
        origin = "Partial background"
    return f"{origin} · {len(document.get('characters') or [])} characters · {len(document.get('terms') or [])} terms"


def _transcription_empty(result: dict[str, Any]) -> bool:
    words = result.get("words") or []
    if any(str(w.get("text", "")).strip() for w in words):
        return False
    return not str(result.get("text") or "").strip()


def _chinese_punctuation_cleanup(target: str, spoken: str | None, translation_made: bool) -> bool:
    """Clean marks only when Chinese is the selected subtitle language.

    If a Chinese translation was made, the working text is that translation.
    If Chinese was selected and translation was skipped because the speech is already Chinese,
    the delivered subtitle is that Chinese transcript.
    """
    if target not in {"zh-Hant", "zh-Hans"}:
        return False
    if translation_made:
        return True
    return same_language(target, spoken)


class StageError(RuntimeError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


class Pipeline:
    def __init__(self, settings, db: Database, speech, llm, lookup):
        self.settings = settings
        self.db = db
        self.speech = speech
        self.llm = llm
        self.lookup = lookup
        self.generation_context = lambda job: nullcontext()
        self._active: dict[str, cancellation.StopSignal] = {}
        self._active_lock = threading.Condition()
        self._spans = {}
        self._subtitle_track = None
        self._speech_info = {}
        self._recovery = None
        self._timings = {}
        self._weights = {}

    def _portrait(self):
        w, h = self._speech_info.get("width"), self._speech_info.get("height")
        return bool(w and h and w < h)

    def _policy(self):
        cfg = self.settings
        width = cfg.max_line_chars
        w, h = self._speech_info.get("width"), self._speech_info.get("height")
        if self._portrait():
            # Fit up to two rows on a portrait picture at the default caption size.
            width = min(width, max(1, int(2 * 0.92 * w / h * 720 / 40 * 2)))
        return Policy(
            width, cfg.max_cue_seconds, cfg.phrase_pause_seconds, cfg.min_cue_seconds, cfg.max_reading_cps
        )

    def _plan_speech(self, words, names=()):
        policy = self._policy()
        cues = build_cues(
            words,
            max_line=policy.width,
            max_seconds=policy.seconds,
            pause_seconds=policy.pause,
            minimum=policy.minimum,
            protected_names=names,
            max_cps=policy.cps,
        )
        self._spans = {c["id"]: (c["word_start"], c["word_end"]) for c in cues}
        return cues

    # ---------- progress ----------
    def _set_stage(self, job_id: str, stage: str, fraction: float = 0.0, detail: str | None = None) -> None:
        cancellation.check()
        if stage != "uploaded":
            self._timings.setdefault(stage, time.monotonic())
        job = self.db.get_job(job_id)
        stages = json.loads(job["planned_stages"])
        # Detection can revise the initial plan after transcription.
        key = (tuple(stages), job["review_mode"])
        if key not in self._weights:
            history = self.db.stage_history(job["review_mode"], stages, bool(job["audio_preprocessing"]))
            self._weights[key] = stage_weights(stages, job["review_mode"], history)
        percent = max(job["percent"], percent_for(stages, stage, fraction, weights=self._weights[key]))
        self.db.update_job(job_id, stage=stage, percent=min(99.9, percent), stage_detail=detail,
                           work_progress=json.dumps(advance_work()))

    def _set_planned(self, job_id: str, stages: list[str]) -> None:
        self.db.update_job(job_id, planned_stages=json.dumps(stages))

    # ---------- run ----------
    def cancel(self, job_id: str, attempt_at: str | None):
        with self._active_lock:
            job = self.db.cancel_job(job_id, attempt_at)
            if job and job["status"] == "cancelled" and job_id in self._active:
                self._active[job_id].stop()
            return job

    def retry(self, job):
        # Stop is visible immediately, but the worker may still be closing a
        # process or writing its last checkpoint. Do not overlap two attempts.
        with self._active_lock:
            if not self._active_lock.wait_for(lambda: job["job_id"] not in self._active, timeout=3):
                raise TimeoutError("The previous attempt is still stopping. Please try again shortly.")
            return self.db.retry_job(job)

    def interrupt_for_shutdown(self) -> None:
        # Preserve the existing recoverable status. This is not the user's Stop action.
        with self._active_lock:
            for signal in self._active.values():
                signal.stop()

    def run_job(self, job_id: str, *, shutdown: threading.Event | None = None) -> None:
        # Serialize registration with Stop so an item just taken from the queue
        # cannot start processing after the caller has cancelled it.
        with self._active_lock:
            if shutdown is not None and shutdown.is_set():
                return
            job = self.db.get_job(job_id)
            if not job or job["status"] not in ("queued", "running") or job_id in self._active:
                return
            signal = self._active[job_id] = cancellation.StopSignal()
        try:
            with cancellation.running(signal):
                # Keep job-local model wrappers, spans and timers out of the shared app.
                copy(self)._run_attempt(job_id, job)
        except cancellation.GenerationCancelled:
            # Stop requires an explicit resume. Shutdown allows automatic recovery.
            pass
        finally:
            with self._active_lock:
                self._active.pop(job_id)
                self._active_lock.notify_all()

    def _run_attempt(self, job_id, job):
        base_llm = self.llm
        self._timings = {}
        self._weights = {}
        self._speech_info = {}
        self._raw_regions = []
        self._alternate_audio = []
        self._spans = {}
        embedded = job.get("subtitle_stream") is not None
        stage = "reading-subtitles" if embedded else "extracting"
        self._work = WorkProgress(lambda data: self.db.update_job(job_id, work_progress=json.dumps(data)))
        try:
            with (self.generation_context(job), getattr(self.lookup, "research_job", nullcontext)(),
                  track_work(self._work)):
                self._recovery = Recovery(job, self.settings)
                self.llm = ResumableModel(base_llm, self._recovery)
                self.db.restart_attempt(job_id)
                # Rebuild the plan for queued jobs created by older app versions, too.
                wants_translation = job["target_language"] != "none" and not same_language(
                    job["target_language"], job.get("requested_spoken_language")
                )
                self._set_planned(
                    job_id,
                    plan_stages(
                        bool(job.get("title")), wants_translation, job["research_enabled"], job["review_mode"],
                        embedded=embedded,
                        convert_script=chinese_conversion(job["target_language"], job.get("requested_spoken_language")),
                        audio_preprocessing=bool(job["audio_preprocessing"]),
                    ),
                )
                self.db.update_job(
                    job_id,
                    status="running",
                    error=None,
                    failed_stage=None,
                    stage=stage,
                    percent=job["percent"],
                    stage_detail="Restoring saved work" if job["percent"] else (
                        "Reading embedded subtitles" if embedded else None
                    ),
                    work_progress=None,
                    research_summary=None,
                    research_status=None,
                    research_ran=0,
                    quality=None,
                    needs_review=0,
                    translation_made=0,
                    translation_skip_reason=None,
                    speech_info=None,
                )
                if embedded:
                    cues, spoken, words, source_log = self._import_track(job)
                else:
                    cues, spoken, words, source_log = self._transcribe(job)
                stage = "researching"
                research_inputs = ["title-and-credits-v2", spoken, [(c["start"], c["text"]) for c in cues]]
                saved = self._recovery.load("research", research_inputs)
                if saved and job["research_enabled"]:
                    document, research_log = saved
                    self.db.save_background(job_id, document)
                    self.db.update_job(job_id, research_ran=1, research_status=document["status"])
                    self._set_stage(job_id, stage, 1, "Restored background from checkpoint")
                else:
                    document, research_log = self._research(job, cues)
                    if document.get("status") == "saved":
                        self._recovery.save("research", [document, research_log], research_inputs)
                self.db.update_job(job_id, research_summary=describe_research(document, research_log))
                names = [
                    v
                    for k in ("characters", "places", "terms")
                    for v in document.get(k, [])
                    if isinstance(v, str)
                ]
                if not embedded and document.get("translations"):
                    from .linked_names import spoken_name_forms
                    names.extend(spoken_name_forms(document, words))
                if names and not embedded:
                    cues = self._plan_speech(words, names)
                    self.db.save_cues(job_id, cues)
                stages = json.loads(self.db.get_job(job_id)["planned_stages"])
                converting = "converting-script" in stages
                logs = [source_log]
                translation_start = 0
                if (not embedded and not converting and job["review_mode"] == "full"
                        and callable(getattr(self.llm, "subtitle_context", None))):
                    from .source_review import review_source
                    stage = "translating" if "translating" in stages else "double-checking"
                    def source_progress(done, total):
                        note_work(done, total, "source lines")
                        self._set_stage(job_id, stage, .15 * done / total,
                                        f"Checking speech in context · {done} of {total} lines")

                    records, audit = review_source(
                        self.llm, cues, document, spoken, self._alternate_audio, source_progress
                    )
                    logs.append(audit)
                    translation_start = .15
                    if records:
                        for cue in cues:
                            cue.setdefault("corrected_text", cue["text"])
                        self.db.replace_cues(job_id, cues)
                        for rec in records:
                            self.db.add_correction(job_id, rec)
                    self._alternate_audio = []
                stage = "converting-script" if converting else "translating"
                translated, coverage = self._translate(job_id, document, spoken, translation_start)
                cues = self._working_cues(job_id, translated)
                if coverage:
                    logs.append(
                        {
                            "check": "script_conversion" if converting else "translation_coverage",
                            "signal": coverage,
                            "after": len(coverage.get("unresolved_ids", [])),
                        }
                    )
                outcome = research_log.get("research_outcome") or document.get("research_outcome")
                if job["research_enabled"] and outcome:
                    logs.append(
                        {
                            "check": "background_research",
                            "outcome": outcome,
                            "metrics": research_log.get("research_metrics", {}),
                            "after": int(
                                outcome
                                in {"unavailable", "partial", "invalid_response", "limit", "ambiguous", "no_match"}
                            ),
                        }
                    )
                confirmed = []
                if translated and job["research_enabled"] and not converting:
                    stage = "verifying-names"
                    self._set_stage(job_id, stage, 0, "Finding names in the subtitles")
                    confirmed = self._lookup_left_names(job_id, cues, document, spoken, logs)
                if job["review_mode"] != "off":
                    stage = "double-checking"
                    self._review(job, cues, document, spoken, translated, words, confirmed, logs, converting)
                stage = "finalizing"
                self._finalize(job, cues, spoken, translated, words, logs, document, converting)
                self._finish(job_id, document, research_log, logs, translated)
                self._recovery.complete()
        except Exception as exc:  # noqa: BLE001 - record the failed stage
            cancellation.check()
            failed = exc.stage if isinstance(exc, StageError) else stage
            message = str(exc) or exc.__class__.__name__
            if not isinstance(exc, (StageError, AudioError, SpeechError)):
                message = f"{exc.__class__.__name__}: {message}"
            if not self.db.update_job(
                job_id, status="failed", failed_stage=failed, error=message[:1000], stage_detail=None
            ):
                return
            self.db.add_monitor(job_id, {"event": "failed", "failed_stage": failed, "error": message[:500]})
            traceback.print_exc()
        finally:
            self.llm = base_llm
            self._recovery = None

    def _import_track(self, job):
        """A timed subtitle track replaces audio processing. Never fall back to GPU work."""
        job_id = job["job_id"]
        media = Path(job["media_path"])
        index = job["subtitle_stream"]
        started = time.monotonic()
        self._set_stage(job_id, "reading-subtitles", 0.0, "Checking the selected subtitle track")
        try:
            info = probe_subtitles(media)
            track = selected_track(info, index, job["subtitle_fingerprint"])
            self._set_stage(job_id, "reading-subtitles", 0.2, "Reading embedded subtitles")
            rows = self._recovery.load("subtitles", info["fingerprint"])
            if not rows:
                rows = extract_subtitles(media, index)
                self._recovery.save("subtitles", rows, info["fingerprint"])
        except EmbeddedError as exc:
            raise StageError("reading-subtitles", str(exc)) from exc

        duration = info["duration"] or rows[-1]["end"]
        # Discard only events wholly past the end. Final validation clips a
        # still-visible last cue to the container boundary at millisecond precision.
        cues = [dict(row, id=i) for i, row in enumerate(rows, 1)
                if round(row["start"] * 1000) < math.floor(duration * 1000 + 1e-6)]
        if not cues:
            raise StageError("reading-subtitles", "No subtitles fall inside this video. Choose another track or audio.")
        self._subtitle_track = track
        self._speech_info = {"duration": duration, "width": info["width"], "height": info["height"]}
        code = track["language"] or job.get("requested_spoken_language")
        if not code:
            code = detect_video_language(None, " ".join(c["text"] for c in cues[:100]))
        spoken = LANGUAGES.get(code, speech_language_name(code) or code)
        target = job["target_language"]
        wants = target != "none" and not same_language(target, code)
        converting = chinese_conversion(target, code)
        reason = None if wants or converting else ("no translation chosen" if target == "none"
                                     else "chosen language matches the subtitle track")
        self._set_stage(job_id, "reading-subtitles", 0.9, f"Importing {len(cues)} subtitles")
        self.db.save_cues(job_id, cues)
        self.db.update_job(job_id, spoken_language=spoken, translation_skip_reason=reason)
        self._set_planned(job_id, plan_stages(bool(job.get("title")), wants, job["research_enabled"],
                                             job["review_mode"], embedded=True, convert_script=converting))
        self._set_stage(job_id, "reading-subtitles", 1.0, f"Imported {len(cues)} subtitles")
        return cues, spoken, [], {
            "check": "embedded_subtitles", "index": index, "cue_count": len(cues),
            "seconds": round(time.monotonic() - started, 3), "after": len(rows) - len(cues),
            "control_action": "Used timed text from the selected subtitle track",
        }

    def _preprocess(self, job_id, wav, identity, metadata):
        """Analyze the recording once, then share its timeline with all recognition attempts."""
        self._set_stage(job_id, "preprocessing", 0.0, "Detecting speech in the audio")
        intervals = self._recovery.load("voice-activity", identity)
        if intervals is not None:
            detail = "Restored speech detection from checkpoint"
        else:
            def scanned(fraction):
                self._set_stage(job_id, "preprocessing", fraction, f"Scanning for speech · {fraction:.0%}")

            intervals = speech_regions(wav, progress=scanned)
            if intervals is None:
                # Empty here tells the HTTP client not to attempt the failed scan on every chunk.
                metadata["voice_detection"] = "unavailable"
                self._set_stage(job_id, "preprocessing", 1.0, "Voice detector unavailable · Using audio pauses")
                return []
            self._recovery.save("voice-activity", intervals, identity)
            detail = "Speech detection complete"
        metadata.update(voice_detection="complete", voice_intervals=len(intervals))
        self._set_stage(job_id, "preprocessing", 1.0, detail)
        return intervals

    def _transcribe(self, job):
        job_id = job["job_id"]
        audio_preprocessing = bool(job["audio_preprocessing"])
        self._set_stage(job_id, "extracting", 0.0)
        work = self.settings.data_dir / "jobs" / job_id
        work.mkdir(parents=True, exist_ok=True)
        try:
            wav = work / "audio.wav"
            selected = job.get("audio_stream")
            info = None
            if selected is not None:
                info = probe_subtitles(Path(job["media_path"]))
                selected_audio_track(info, selected, job.get("audio_fingerprint"))

            def identity():
                stat = wav.stat()
                return [stat.st_size, stat.st_mtime_ns]

            metadata = self._recovery.load("audio", identity()) if wav.is_file() else None
            if not metadata:
                metadata = {}
                wav = extract_audio(
                    Path(job["media_path"]),
                    wav,
                    progress=lambda frac: self._set_stage(job_id, "extracting", frac),
                    metadata=metadata,
                    audio_preprocessing=audio_preprocessing,
                    audio_stream=selected,
                    inspected=info,
                )
                self._recovery.save("audio", metadata, identity())
        except (AudioError, EmbeddedError) as exc:
            raise StageError("extracting", str(exc)) from exc
        self._set_stage(job_id, "extracting", 1.0)
        speech_options = {"audio_preprocessing": audio_preprocessing}
        if audio_preprocessing:
            intervals = self._preprocess(job_id, wav, identity(), metadata)
            if isinstance(self.speech, HttpSpeechClient):
                speech_options["voice_intervals"] = intervals
        self._set_stage(job_id, "transcribing", 0.0)

        metadata["audio_preprocessing"] = audio_preprocessing
        speech_status = dict(metadata)
        target = job["target_language"]
        requested = job.get("requested_spoken_language")
        has_title = bool((job.get("title") or "").strip())

        def plan_for(source):
            self._set_planned(job_id, plan_stages(
                has_title, target != "none" and not same_language(target, source),
                job["research_enabled"], job["review_mode"],
                convert_script=chinese_conversion(target, source),
                audio_preprocessing=audio_preprocessing,
            ))

        def on_details(info):
            # An unavailable hint can add a whole translation pass. Reserve its
            # share before reporting any more completed audio chunks.
            if info.get("hint_ignored") and not speech_status.get("hint_ignored") and same_language(target, requested):
                plan_for(None)
            speech_status.update(info)
            self.db.update_job(job_id, speech_info=json.dumps(speech_status, ensure_ascii=False))
            if info.get("completed_chunks") == 0 and info.get("chunks"):
                on_progress(0.0)

        def on_progress(frac: float, *, confirmed=False) -> None:
            # Some older adapters only reveal an ignored hint in the final
            # response. Publishing 100% too early pins monotone progress at 99.9%.
            if frac >= 1.0 and not confirmed:
                return
            total = speech_status.get("chunks")
            done = speech_status.get("completed_chunks")
            detail = f"Audio processed {frac:.0%}"
            if total and done is not None:
                note_work(done, total, "audio chunks")
                detail = f"Audio chunk {done} of {total}"
                reused = speech_status.get("reused_chunks")
                if reused:
                    detail += f" · {reused} restored"
            self._set_stage(job_id, "transcribing", frac, detail)

        on_progress.details = on_details

        empty_log = {
            "check": "empty_transcription",
            "signal": 0,
            "target": 0,
            "control_action": "transcription contained text; no action",
            "retried": False,
        }
        try:
            chosen_language = speech_language_name(job.get("requested_spoken_language"))

            def recognize():
                return self.speech.transcribe(
                    wav, work, on_progress, language=chosen_language, **speech_options
                )

            result = recognize()
            if audio_preprocessing and _transcription_empty(result):
                empty_log["signal"] = 1
                empty_log["retried"] = True
                note_retry()
                result = recognize()
                if _transcription_empty(result):
                    empty_log["control_action"] = (
                        "transcription was empty; ran the speech model once more, and it was still empty"
                    )
                    empty_log["after"] = 1
                else:
                    empty_log["control_action"] = "transcription was empty; ran the speech model once more"
                    empty_log["after"] = 0
            else:
                empty_log["after"] = 0
            if (job["review_mode"] == "full" and audio_preprocessing and result.get("words")
                    and isinstance(self.speech, HttpSpeechClient) and result.get("duration")
                    and not chinese_conversion(target, result.get("language"))):
                def replay_progress(done, total):
                    note_work(done, total, "speech excerpts")
                    self._set_stage(job_id, "transcribing", .94 + .05 * done / total,
                                    f"Listening again · Excerpt {done+1} of {total}")
                self._alternate_audio = self.speech.review_windows(wav, work, result, replay_progress)
                metadata["replayed_windows"] = len(self._alternate_audio)
        except SpeechError as exc:
            raise StageError("transcribing", str(exc)) from exc
        finally:
            # Release the speech models before any language-model call.
            try:
                released = self.speech.release()
            except Exception:
                released = False
            if released is not None:
                metadata["release_confirmed"] = released
        self._raw_regions = result.get("raw_regions") or []
        spoken = result.get("language")
        if not spoken and not result.get("hint_ignored"):
            spoken = job.get("requested_spoken_language")
        inferred = result.get("inferred_language")
        self._speech_info = {
            **metadata,
            **{
                k: result[k]
                for k in (
                    "model",
                    "aligner",
                    "language_source",
                    "hint_ignored",
                    "detected_language",
                    "detected_languages",
                    "inferred_language",
                    "chunks",
                    "reused_chunks",
                    "warnings",
                    "speech_repairs",
                )
                if k in result
            },
        }
        self._speech_info["duration"] = metadata.get("duration") or result.get("duration")
        self._speech_info.setdefault(
            "language_source",
            "requested" if job.get("requested_spoken_language") else "detected" if spoken else "unknown",
        )
        words = []
        rejected = 0
        for w in result.get("words") or []:
            text = str(w.get("text", "")).strip()
            start, end = float(w.get("start", 0)), float(w.get("end", 0))
            if not text:
                continue
            if not math.isfinite(start) or not math.isfinite(end):
                raise StageError("transcribing", "Speech service returned invalid timestamps")
            item = dict(w, text=text, start=max(0.0, start), end=max(0.0, start, end))
            if start < 0 or end <= start:
                item["timing"] = "estimated"
                rejected += 1
            words.append(item)
        if not words:
            raise StageError("transcribing", "No timed speech was recovered from this audio")
        if any(w["start"] < prev["start"] for prev, w in zip(words, words[1:])):
            raise StageError("transcribing", "Speech service returned out-of-order word times")
        empty_log["after"] += rejected + len(self._speech_info.get("warnings") or [])
        if not spoken and not inferred and self._speech_info["language_source"] == "unknown":
            inferred = detect_video_language(None, "".join(w["text"] for w in words))
            if inferred:
                self._speech_info.update(language_source="inferred", inferred_language=inferred)
        cues = self._plan_speech(words)
        # Both explicit Chinese script choices use the generic "Chinese" audio
        # hint. Avoid an extra identical track when the text already fits the
        # requested source script, but honour the actual transcript if it differs.
        if (requested == target and target in {"zh-Hans", "zh-Hant"}
                and normalize_spoken(spoken) == "zh" and not result.get("hint_ignored")):
            try:
                convert = script_converter(target)
            except (ImportError, OSError, ValueError) as exc:
                raise StageError("converting-script", "Cannot load OpenCC. Check the API requirements.") from exc
            if all(convert(c["text"]) == c["text"] for c in cues):
                spoken = LANGUAGES[target]
        self.db.save_cues(job_id, cues)
        self.db.update_job(
            job_id,
            spoken_language=spoken or inferred,
            speech_info=json.dumps(self._speech_info, ensure_ascii=False),
        )

        # Now the spoken language is known: drop translation if it equals the spoken language.
        if target == "none":
            self.db.update_job(job_id, translation_skip_reason="no translation chosen")
        elif same_language(target, spoken) and not chinese_conversion(target, spoken):
            self.db.update_job(job_id, translation_skip_reason="chosen language is the spoken language")
        plan_for(spoken)
        on_progress(1.0, confirmed=True)
        self._save_word_times(job_id, words, cues)
        return cues, spoken or inferred, words, empty_log

    def _research(self, job, cues) -> tuple[dict[str, Any], dict[str, Any]]:
        job_id = job["job_id"]
        title = (job.get("title") or "").strip()
        target = job["target_language"]
        job_now = self.db.get_job(job_id)
        stages = json.loads(job_now["planned_stages"])
        include_translations = "translating" in stages
        if not job["research_enabled"] or not title:
            reason = "no reliable title" if job["research_enabled"] else "disabled by user"
            doc = skipped_document(job_id, reason)
            self.db.save_background(job_id, doc)
            self.db.update_job(job_id, research_ran=0, research_status="skipped")
            return doc, {
                "started": False,
                "tool_calls": [],
                "skip_reason": reason,
                "failed": False,
                "disabled": not job["research_enabled"],
            }
        self._set_stage(job_id, "researching", 0.0, "Looking up the title and series")
        excerpt = research_excerpt(cues)
        reused = self._saved_lore_document(job, cues)
        if reused is not None:
            self.db.save_background(job_id, reused)
            self.db.update_job(job_id, research_ran=1, research_status=reused["status"])
            self._set_stage(job_id, "researching", 1.0)
            return reused, {
                "started": False,
                "tool_calls": [],
                "reused_saved_lore": True,
                "research_outcome": "cached",
                "failed": False,
                "series": reused.get("series"),
            }
        agent = ResearchAgent(self.llm, self.lookup, self.db, self.settings.max_agent_tool_calls)
        try:
            out = agent.run(
                job_id,
                title,
                excerpt,
                target,
                include_translations,
                spoken_language=job_now.get("spoken_language"),
                dialogue="\n".join(c["text"] for c in cues),
                progress=lambda f, message: self._set_stage(job_id, "researching", f, message),
            )
            doc, log = out["document"], out["log"]
        except Exception as exc:  # research failure never fails the job
            doc = skipped_document(job_id, f"research failed: {exc}", title)
            self.db.save_background(job_id, doc)
            log = {
                "started": True,
                "tool_calls": [],
                "failed": True,
                "research_outcome": "unavailable",
                "skip_reason": doc["skip_reason"],
            }
        self.db.update_job(job_id, research_ran=1, research_status=doc["status"])
        self._set_stage(job_id, "researching", 1.0)
        doc = self._reuse_knowledge(job, doc, log, cues)
        return doc, log

    def _saved_lore_document(self, job, cues):
        """Reuse checked title or series lore before fetching and reading pages again."""
        from .knowledge import KnowledgeStore

        queries = title_queries(job.get("title") or "")
        if not queries:
            return None
        title = queries[0]
        store = KnowledgeStore(self.settings.data_dir / "knowledge")
        stored = store.find_saved_title(title, None)
        lore = (stored.get("lore") or "").strip()
        # An old summary without source identity or a verification date must be refreshed.
        if not store.fresh_title(stored) or not (lore or stored.get("characters") or stored.get("terms")):
            return None
        target = job.get("target_language")
        language = detect_video_language(self.db.get_job(job["job_id"]).get("spoken_language"), "")
        if target and target != "none" and (
            stored.get("target_language") != target
            or (language and stored.get("source_language") and stored["source_language"] != language)
            or (language == "ja" and target.startswith("zh")
                and ("related_sources" not in stored or stored.get("credits_version") != 2))
        ):
            return None
        known = stored.get("characters") or []
        aliases = store.verified_names(title, stored.get("series"), language, target)
        sources = [item["source"] for item in aliases.values()]
        matches = relevant_names([*known, *sources], "\n".join(c["text"] for c in cues))
        doc = {
            "job_id": job["job_id"],
            "status": "saved",
            "title": title,
            "series": stored.get("series"),
            "characters": list(dict.fromkeys([*matches, *known]))[:30],
            "places": stored.get("places") or [],
            "character_genders": stored.get("character_genders") or [],
            "source_identity": stored.get("source_identity") or {},
            "source_language": stored.get("source_language"),
            "related_sources": stored.get("related_sources") or [],
            "display_title": stored.get("display_title") or title,
            "terms": list(stored.get("terms") or []),
            "dropped_notes": list(stored.get("dropped_notes") or []),
            "source": stored.get("source"),
            "skip_reason": None,
            "world": lore,
            "lore": lore,
            "reused_saved_lore": True,
            "research_title": title,
        }
        if target and target != "none":
            doc["target_language"] = target
            doc["target_spellings"] = stored.get("target_spellings") or []
            previous = stored.get("translations") if stored.get("target_language") == target else {}
            translated = {
                kind: list((previous or {}).get(kind) or []) for kind in ("characters", "places", "terms")
            }
            verified = {a["source"]: a["translated"] for a in aliases.values()}
            # Do not flatten linked cast evidence back into an uncited alias.
            for item in translated["characters"]:
                if isinstance(item, dict) and item.get("evidence_url"):
                    verified.pop(item.get("source"), None)
            translated["characters"] = [item for item in translated["characters"]
                                        if isinstance(item, dict) and item.get("source") not in verified]
            translated["characters"].extend({"source": k, "translated": v} for k, v in verified.items())
            doc["translations"] = translated
            doc["verified_alias_count"] = len(aliases)
        return doc

    def _reuse_knowledge(self, job, doc, log, cues):
        from .knowledge import KnowledgeStore

        store = KnowledgeStore(self.settings.data_dir / "knowledge")
        title = (doc or {}).get("research_title") or next(iter(title_queries(job.get("title") or "")), "")
        series = log.get("series") or (doc or {}).get("series")
        if series and doc is not None:
            doc["series"] = series
        if title and doc and doc.get("status") == "saved":
            stored = store.load_title(title, series)
            if (
                not (doc.get("lore") or doc.get("world"))
                and store.fresh_title(stored)
                and stored.get("source_identity") == doc.get("source_identity")
                and stored.get("source") == doc.get("source")
            ):
                doc["lore"] = stored["lore"]
                doc["world"] = stored["lore"]
            store.save_title_lore(
                title,
                series,
                doc.get("lore") or doc.get("world") or "",
                list(doc.get("terms") or []),
                list(doc.get("dropped_notes") or []),
                list(doc.get("characters") or []),
                evidence=doc,
            )
        if doc is not None:
            self.db.save_background(job["job_id"], doc)
        return doc

    def _save_word_times(self, job_id: str, words: list[dict[str, Any]], cues: list[dict[str, Any]]) -> None:
        out = self.settings.data_dir / "jobs" / job_id
        out.mkdir(parents=True, exist_ok=True)
        doc = {
            "job_id": job_id,
            "source": self._speech_info.get("aligner") or self._speech_info.get("model") or "unknown",
            "speech": self._speech_info,
            "note": "Token times are in seconds. Estimates and restored text are marked separately.",
            "words": assign_cue_ids(words, cues),
            "raw_regions": getattr(self, "_raw_regions", []),
            "spans": [source_span(c) for c in cues if "word_start" in c],
        }
        atomic_text(out / "word_times.json", json.dumps(doc, ensure_ascii=False, indent=2))

    def _working_cues(self, job_id: str, translation_made: bool) -> list[dict[str, Any]]:
        rows = self.db.get_cues(job_id)
        out = []
        for c in rows:
            item = dict(c)
            if c["id"] in self._spans:
                item["word_start"], item["word_end"] = self._spans[c["id"]]
            if translation_made:
                item["text"] = c.get("translated_text") or ""
            else:
                item["text"] = c.get("corrected_text") or c.get("original_text") or ""
            out.append(item)
        return out

    def _store_working(self, job_id: str, cues: list[dict[str, Any]], translation_made: bool) -> None:
        rows = []
        for c in cues:
            row = {
                "id": c["id"],
                "start": c["start"],
                "end": c["end"],
                "original_text": c.get("original_text") or "",
                "corrected_text": c.get("corrected_text"),
                "translated_text": c.get("translated_text"),
            }
            if translation_made:
                row["translated_text"] = c.get("text") or ""
            else:
                row["corrected_text"] = c.get("text") or ""
                if not row["original_text"]:
                    row["original_text"] = c.get("text") or ""
            rows.append(row)
        self.db.replace_cues(job_id, rows)

    def _review(self, job, cues, document, spoken, translated, words, confirmed, logs, converting=False):
        """Language review only. Keep cue IDs stable until all review and name checks finish."""
        job_id, target = job["job_id"], job["target_language"]
        focused = job["review_mode"] == "focused"
        clean_marks = not converting and _chinese_punctuation_cleanup(target, spoken, translated)
        checker = GrammarChecker(self.llm, self.settings.window_size, self.settings.context_size)
        checked_lines = {c["id"]: c["text"] for c in cues} if confirmed else {}
        work = []
        for cue in cues:
            text = cue["text"]
            item = {"id": cue["id"], "start": cue["start"], "end": cue["end"], "text": text}
            if translated:
                item["source_text"] = join_spaced_digits(cue.get("corrected_text") or cue["original_text"])
            work.append(item)

        def report(fraction, detail):
            self._set_stage(job_id, "double-checking", fraction, detail)

        def compare_progress(fraction):
            done = round(fraction * len(work))
            note_work(done, len(work), "source lines")
            report(0.45 * fraction, f"Compared {done} of {len(work)} lines with the source")

        offset = 0
        if translated and not focused:
            report(0, "Comparing each line with the source")
            review = checker.review_finished(
                work,
                document,
                chinese_marks_removed=clean_marks,
                spoken_language=spoken,
                target_language=target,
                progress=compare_progress,
            )
            for item in work:
                item["text"] = review["texts"].get(item["id"], item["text"])
            for rec in review["records"]:
                self.db.add_correction(job_id, rec)
            covered = review.get("coverage", {})
            logs.append(
                {
                    "check": "finished_subtitle_source_review",
                    "coverage": covered,
                    "after": len(covered.get("unresolved_ids", [])),
                    "signal": {
                        "cues_read": covered.get("completed", len(work) if review["ran"] else 0),
                        "passes": 1,
                        "ran": review["ran"],
                        "flagged_line_rerun": False,
                    },
                    "target": "each translated line matches the source of the same cue",
                    "control_action": (
                        "compared translated lines with the source dialogue"
                        if review["ran"]
                        else "kept the current lines after an unusable source review"
                    ),
                    "changes": review["records"],
                }
            )
            offset = 0.45

        ids = None
        if focused:
            report(0, "Finding lines that need a closer look")
            ids = focused_review_ids(
                work, self.db.get_corrections(job_id), self._policy().width, target_language=target
            )
        count = len(work)
        label = "flagged lines" if focused else "lines"

        def selected(total):
            nonlocal count
            count = total
            note_work(0, total, label)
            report(offset, f"Reviewing {total} {label}" if total else "No lines need review")

        def progress(fraction):
            note_work(round(fraction * count), count, label)
            report(
                offset + (0.95 - offset) * fraction, f"Processed {round(fraction * count)} of {count} {label}"
            )

        try:
            result = checker.check(
                work,
                document,
                only_ids=ids,
                progress=progress,
                selected=selected,
                chinese_marks_removed=clean_marks,
                spoken_language=spoken,
                target_language=target,
            )
        except Exception as exc:
            raise StageError("double-checking", f"language model failed: {exc}") from exc

        for cue, item in zip(cues, work):
            cue["text"] = result["texts"].get(cue["id"], item["text"])
        for rec in result["records"]:
            self.db.add_correction(job_id, rec)
        covered = result.get("coverage", {})
        count = covered.get("completed", count)
        pending = len(covered.get("unresolved_ids", []))
        result_message = (
            f"Reviewed {count} {label}, {pending} could not be checked"
            if pending
            else f"Reviewed {count} {label}"
            if count
            else "No lines needed AI review"
        )
        logs.append(
            {
                "coverage": covered,
                "after": len(covered.get("unresolved_ids", [])),
                "check": "focused_subtitle_review" if focused else "whole_subtitle_sense_fix",
                "signal": {
                    "cues_read": count,
                    "total_cues": len(cues),
                    "passes": int(count > 0),
                    "flagged_line_rerun": False,
                },
                "target": "suspected errors" if focused else "all subtitle lines",
                "control_action": result_message,
                "changes": sum(1 for r in result["records"] if r["kind"] == "grammar_change"),
                "rejected": len(result["rejected"]),
            }
        )
        if translated:
            if self._subtitle_track is None and not converting:
                self._fix_researched_source(job_id, cues, document, spoken, result["records"])
            if self._subtitle_track is None and not focused and not checker.unavailable:
                from .opening_word import fix_opening_copula

                changes = fix_opening_copula(cues, words, self.llm, target)
                self._record_changes(job_id, changes, logs, "opening_word_keeps_spoken_meaning")
            if not checker.unavailable:
                from .meaning_review import check_meaning

                changes, flags = check_meaning(
                    self.llm,
                    cues,
                    target,
                    self._policy(),
                    progress=lambda f, detail: report(0.95 + 0.04 * f, detail),
                )
                self._record_changes(job_id, changes, logs, "source_meaning_comparison")
                for flag in flags:
                    self.db.add_correction(job_id, flag)
            if confirmed:
                from .name_lookup import protect_verified_spans

                changes, unresolved = protect_verified_spans(cues, confirmed, checked_lines)
                self._record_changes(job_id, changes, logs, "confirmed_name_kept")
                if unresolved:
                    logs.append(
                        {"check": "uncertain_name_edits", "after": len(unresolved), "issues": unresolved}
                    )
        report(1, result_message)

    def _record_changes(self, job_id, changes, logs, check):
        if not changes:
            return
        for item in changes:
            self.db.add_correction(
                job_id, {"kind": "grammar_change", "reason": check.replace("_", " "), **item}
            )
        logs.append(
            {
                "check": check,
                "signal": len(changes),
                "changes": changes,
                "control_action": f"{check.replace('_', ' ')} affected {len(changes)} lines",
            }
        )

    def _fix_researched_source(self, job_id, cues, document, spoken, records):
        """Keep a verified correction on the original Japanese track as well."""
        from .support_apply import glossary_entries
        from .japanese import has_japanese, subtitle_reading

        entries = glossary_entries(document)
        by_id = {c["id"]: c for c in cues}
        for rec in records:
            if rec.get("kind") != "grammar_change":
                continue
            old_span = str(rec.get("original") or "").strip()
            new_span = str(rec.get("corrected") or "").strip()
            cue = by_id.get(rec.get("cue_id"))
            if not old_span or not new_span or cue is None:
                continue
            source = cue.get("corrected_text") or cue.get("original_text") or ""
            if old_span not in source:
                continue
            want = None
            entry_name = None
            for item in entries:
                forms = {
                    str(item.get("translated") or ""),
                    str(item.get("name") or ""),
                    str(item.get("alias") or ""),
                }
                forms |= {str(p.get("translated") or "") for p in item.get("translated_parts") or []}
                if (
                    new_span in forms
                    and rec.get("support_entry") == item.get("entry")
                    and item.get("entry")
                    and document.get("source")
                ):
                    alias = str(item.get("alias") or "")
                    name = str(item.get("name") or "")
                    from .languages import source_is_japanese

                    if source_is_japanese(spoken, source):
                        want = (
                            alias if alias and has_japanese(alias) else (name if has_japanese(name) else None)
                        )
                    else:
                        # Do not choose a source-language form by treating Chinese characters as Japanese.
                        want = None
                    # A translated surname must not expand to a whole full name.
                    for part in item.get("translated_parts") or []:
                        if part.get("translated") == new_span and part.get("source"):
                            want = part["source"]
                    entry_name = item.get("entry")
                    break
            if not want or want == old_span or source.count(old_span) != 1:
                continue
            reading = subtitle_reading(old_span)
            if not reading or reading != subtitle_reading(want) or len(old_span) < 2:
                continue
            fixed = source.replace(old_span, want, 1)
            cue["corrected_text"] = fixed
            self.db.add_correction(
                job_id,
                {
                    "cue_id": cue["id"],
                    "kind": "grammar_change",
                    "original": old_span,
                    "corrected": want,
                    "reason": "replaced the same misheard span in the source subtitle with the researched source-language form",
                    "support_entry": entry_name,
                },
            )

    def _finalize(self, job, cues, spoken, translated, words, logs, document=None, converting=False):
        """Timestamp, display and file safety always run, including with all AI options off."""
        job_id, target = job["job_id"], job["target_language"]
        self._set_stage(job_id, "finalizing", 0, "Checking subtitle coverage")
        if converting:
            # An optional AI reviewer may return text in the source script.
            for cue in cues:
                if cue["text"] != cue["translated_text"]:
                    cue["text"] = script_converter(target)(cue["text"])
        elif translated:
            self._record_changes(
                job_id, correct_cues_spaced_numbers(cues), logs, "spaced_digits_are_one_number"
            )
            for rec in check_honorifics(cues, document, spoken, target):
                self.db.add_correction(job_id, rec)
            if self._subtitle_track is None and not self._portrait():
                mapping = reflow_translations(cues, words, self._policy(), logs,
                                              clean_marks=_chinese_punctuation_cleanup(target, spoken, translated))
                self.db.remap_cue_diagnostics(job_id, mapping)
        self._set_stage(job_id, "finalizing", 0.5, "Checking timing and readability on both tracks")
        logs.extend(
            finish_cues(
                cues,
                words,
                translated=translated,
                clean_marks=not converting and _chinese_punctuation_cleanup(target, spoken, translated),
                duration=self._speech_info["duration"],
                policy=self._policy(),
                target=target,
                flags=self.db.get_corrections(job_id),
                document=document,
                embedded=self._subtitle_track is not None,
            )
        )
        self._store_working(job_id, cues, translated)
        if self._subtitle_track is None:
            self._save_word_times(job_id, words, cues)
        for entry in logs:
            self.db.add_monitor(job_id, entry)
        self._set_stage(job_id, "finalizing", 0.85, "Writing subtitle files")

    def _translate(self, job_id, document, spoken, start_fraction=0):
        job = self.db.get_job(job_id)
        stages = json.loads(job["planned_stages"])
        if "converting-script" in stages:
            return self._convert_script(job)
        if "translating" not in stages:
            return False, {}
        cues = self.db.get_cues(job_id)
        work = [
            {
                "id": c["id"],
                "start": c["start"],
                "end": c["end"],
                "text": join_spaced_digits(c.get("corrected_text") or c.get("original_text") or ""),
            }
            for c in cues
        ]
        translator = Translator(
            self.llm, self.settings.window_size, self.settings.context_size, self._policy().width
        )
        def translation_progress(fraction):
            done = round(fraction * len(work))
            note_work(done, len(work), "lines")
            value = start_fraction + (1 - start_fraction) * fraction
            self._set_stage(job_id, "translating", value, f"Processed {done} of {len(work)} lines")

        try:
            translation_progress(0)
            out = translator.translate(
                work,
                document,
                job["target_language"],
                progress=translation_progress,
                spoken_language=spoken,
                verify_names=bool(job["research_enabled"]),
            )
        except Exception as exc:
            raise StageError("translating", f"language model failed: {exc}") from exc
        for c in cues:
            c["translated_text"] = out["texts"][c["id"]]
        self.db.replace_cues(job_id, cues)
        for fl in out["flags"]:
            self.db.add_correction(job_id, fl)
        self.db.update_job(job_id, translation_made=1)
        self._set_stage(job_id, "translating", 1.0)
        return True, out.get("coverage", {})

    def _convert_script(self, job):
        """Keep cue IDs, timestamps and the source track. No language model is needed."""
        job_id, target = job["job_id"], job["target_language"]
        cues = self.db.get_cues(job_id)
        count = len(cues)
        self._set_stage(job_id, "converting-script", 0, "Loading the local Chinese dictionary")
        try:
            convert = script_converter(target)
        except (ImportError, OSError, ValueError) as exc:
            raise StageError("converting-script", "Cannot load OpenCC. Check the API requirements.") from exc
        for index, cue in enumerate(cues, 1):
            cue["translated_text"] = convert(cue["corrected_text"] or cue["original_text"])
            if index % 100 == 0 or index == count:
                note_work(index, count, "lines")
                self._set_stage(job_id, "converting-script", index / count, f"Converted {index} of {count} lines")
        self.db.replace_cues(job_id, cues)
        self.db.update_job(job_id, translation_made=1)
        return True, {"requested": count, "completed": count, "unresolved_ids": []}

    def _lookup_left_names(self, job_id, cues, document, spoken, logs):
        """Replace original-language names left after translation, only with a checked page form."""
        from .knowledge import KnowledgeStore
        from .name_lookup import resolve_names

        job = self.db.get_job(job_id)
        title = (document or {}).get("research_title") or next(iter(title_queries(job.get("title") or "")), "")
        if job.get("title") and not title:
            logs.append({"check": "name_lookup", "error": "Invalid work title", "after": 1})
            return []
        series = (document or {}).get("series")
        store = KnowledgeStore(self.settings.data_dir / "knowledge")
        work = []
        for c in cues:
            work.append(
                {
                    "id": c["id"],
                    "text": c.get("text") or c.get("translated_text") or "",
                    "source_text": c.get("corrected_text") or c.get("original_text") or "",
                }
            )
        try:
            dependencies = [work, document, spoken]
            out = self._recovery.load("names", dependencies)
            if out is None:
                out = resolve_names(
                    self.llm,
                    self.lookup,
                    store,
                    work,
                    title,
                    series,
                    spoken,
                    job["target_language"],
                    document=document,
                    progress=lambda f, detail: self._set_stage(job_id, "verifying-names", f, detail),
                )
                self._recovery.save("names", out, dependencies)
            else:
                out["texts"] = {int(k): v for k, v in out["texts"].items()}
                self._set_stage(job_id, "verifying-names", 0.95, "Restored name checks from checkpoint")
        except Exception as exc:
            logs.append({"check": "name_lookup", "error": type(exc).__name__, "after": 1})
            self.db.update_job(
                job_id, research_summary=f"{job['research_summary']} · Name lookup unavailable"
            )
            return []
        for c in cues:
            new_text = out["texts"].get(c["id"])
            if new_text is None:
                continue
            c["text"] = new_text
            c["translated_text"] = new_text
        for ch in out["log"].get("replacements") or []:
            self.db.add_correction(
                job_id,
                {
                    "cue_id": ch["cue_id"],
                    "kind": "grammar_change",
                    "original": ch["original"],
                    "corrected": ch["corrected"],
                    "reason": ch.get("reason") or "reviewed name spelling",
                    "support_entry": ch.get("evidence_url"),
                },
            )
        self.db.add_monitor(job_id, {"check": "name_lookup", **out["log"]})
        confirmed = out["log"].get("confirmed") or []
        coverage = out["log"].get("coverage", {})
        unknown = out["log"].get("unresolved", [])
        unresolved_ids = {v["cue_id"] for v in unknown if v.get("cue_id")}
        unresolved_ids.update(coverage.get("unresolved_batch_ids") or [])
        logs.append(
            {
                "check": "name_coverage",
                "signal": coverage,
                "after": len(unknown) + coverage.get("failed_batches", 0),
                "unresolved_ids": sorted(unresolved_ids),
                "issues": [
                    {"cue_id": issue["cue_id"], "track": "translated",
                     "reason": str(issue.get("reason") or "Check this name against the source")[:240]}
                    for issue in unknown if issue.get("cue_id")
                ],
            }
        )
        names = {item.get("source_name") for item in confirmed if item.get("source_name")}
        replacements = len(out["log"].get("replacements") or [])
        summary = f"Distinct names checked and verified ({len(names)})"
        summary += " · 1 change" if replacements == 1 else f" · {replacements} changes"
        if unknown:
            summary += " · 1 mention needs review" if len(unknown) == 1 else f" · {len(unknown)} mentions need review"
        if out["log"].get("name_errors"):
            summary += " · Some names could not be checked"
        self.db.update_job(job_id, research_summary=f"{job['research_summary']} · {summary}")
        self._set_stage(job_id, "verifying-names", 1, summary)
        return confirmed

    def _finish(self, job_id, document, research_log, checks, translation_made) -> None:
        cancellation.check()
        job = self.db.get_job(job_id)
        cues = self.db.get_cues(job_id)
        out = self.settings.data_dir / "jobs" / job_id
        out.mkdir(parents=True, exist_ok=True)
        files = verified_exports(cues, translation_made, self._speech_info["duration"])
        for filename, body in files.items():
            cancellation.check()
            atomic_text(out / filename, body)
        stage_times = list(self._timings.items())
        elapsed = {
            stage: round(stop - start, 3)
            for (stage, start), stop in zip(stage_times, [v for k, v in stage_times[1:]] + [time.monotonic()])
        }
        actions = [entry.get("control_action") for entry in checks]
        if research_log.get("started") and document["status"] == "skipped":
            actions.insert(0, "background research was skipped")
        remaining = 0
        for entry in checks:
            after = entry.get("after")
            if isinstance(after, dict):
                remaining += sum(int(v) for v in after.values() if isinstance(v, (int, float)))
            elif isinstance(after, (int, float)):
                remaining += int(after)
        needs_review = remaining > 0
        corrections = self.db.get_corrections(job_id)
        quality = {
            "signal": remaining,
            "target": 0,
            "cue_count": len(cues),
            "media": {key: self._speech_info.get(key) for key in ("width", "height", "duration")},
            "speech": {} if self._subtitle_track is not None else self._speech_info,
            "subtitle_track": self._subtitle_track,
            "retries": self._work.retries,
            "stage_seconds": elapsed,
            "checkpoints_reused": self._recovery.reused,
            "checkpoint_storage_ok": self._recovery.active,
            "research_outcome": research_log.get("research_outcome") or document.get("research_outcome"),
            "research_metrics": research_log.get("research_metrics", {}),
            "review_mode": job["review_mode"],
            "checks": checks,
            "needs_review": needs_review,
            "control_action": "; ".join(a for a in actions if a),
            "word_times": None if self._subtitle_track is not None else "word_times.json",
            "flagged_line_rerun": False,
        }
        atomic_text(out / "monitor.json", json.dumps(quality, ensure_ascii=False, indent=2))
        if not self.db.update_job(
            job_id,
            status="done",
            stage="done",
            stage_detail=None,
            percent=100.0,
            needs_review=1 if needs_review else 0,
            quality=json.dumps(quality, ensure_ascii=False),
        ):
            raise cancellation.GenerationCancelled()
        self.db.add_monitor(
            job_id,
            {
                "research_ran": bool(research_log.get("started")),
                "research_status": document.get("status"),
                "research_summary": job.get("research_summary"),
                "review_mode": job["review_mode"],
                "tool_calls": research_log.get("tool_calls", []),
                "research_metrics": quality["research_metrics"],
                "research_outcome": quality["research_outcome"],
                "title": job.get("title"),
                "research_title": document.get("research_title"),
                "source": document.get("source"),
                "skip_reason": document.get("skip_reason"),
                "target_language": job["target_language"],
                "spoken_language": job.get("spoken_language"),
                "translation_made": translation_made,
                "translation_skip_reason": self.db.get_job(job_id).get("translation_skip_reason"),
                "changes": sum(1 for c in corrections if c["kind"] == "grammar_change"),
                "flags": sum(1 for c in corrections if c["kind"].endswith("flag")),
                "signal": remaining,
                "target": 0,
                "checks": checks,
                "control_action": quality["control_action"],
                "flagged_line_rerun": False,
            },
        )


class Worker:
    """Single background worker thread in the API process. Jobs run one at a time."""

    def __init__(self, pipeline: Pipeline, db: Database):
        self.pipeline = pipeline
        self.db = db
        self.queue: queue.Queue[str] = queue.Queue()
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        for job_id in self.db.unfinished_running():
            self.db.update_job(job_id, status="queued")
        for job_id in self.db.queued_jobs():
            self.queue.put(job_id)
        self.thread = threading.Thread(target=self._loop, name="subtitle-worker", daemon=True)
        self.thread.start()

    def submit(self, job_id: str) -> None:
        self.queue.put(job_id)

    def stop(self) -> None:
        self._stop.set()
        self.pipeline.interrupt_for_shutdown()
        self.queue.put("")
        if self.thread is not None:
            self.thread.join(timeout=3)

    def _loop(self) -> None:
        while not self._stop.is_set():
            job_id = self.queue.get()
            if not job_id or self._stop.is_set():
                continue
            job = self.db.get_job(job_id)
            if job and job["status"] == "queued":
                self.pipeline.run_job(job_id, shutdown=self._stop)
