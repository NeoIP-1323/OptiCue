"""Progress calculation. Skipped stages are left out so the bar still reaches 100%."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from math import isfinite
from statistics import median

from . import cancellation

_current = ContextVar("subtitle_work", default=None)


class WorkProgress:
    """Per-attempt counts. Counters belong to the current pass, retries to the whole job."""

    def __init__(self, publish):
        self.publish = publish
        self.retries = 0
        self.pending = None
        self.counts = None

    def snapshot(self):
        completed, total, unit = self.counts or (0, 0, "")
        return dict(completed=completed, total=total, unit=unit, retries=self.retries)

    def advance(self):
        self.counts, self.pending = self.pending, None
        return self.snapshot()


@contextmanager
def track_work(progress):
    token = _current.set(progress)
    try:
        yield
    finally:
        _current.reset(token)


def note_work(completed: int, total: int, unit: str):
    cancellation.check()
    tracker = _current.get()
    if tracker is not None:
        tracker.pending = (max(0, min(completed, total)), total, unit)


def advance_work():
    tracker = _current.get()
    return tracker.advance() if tracker is not None else None


def note_retry():
    cancellation.check()
    tracker = _current.get()
    if tracker is not None:
        tracker.retries += 1
        tracker.publish(tracker.snapshot())


STAGE_LABELS = {
    "uploaded": "Uploaded",
    "reading-subtitles": "Reading built-in subtitles",
    "extracting": "Extracting audio",
    "preprocessing": "Audio preprocessing",
    "transcribing": "Transcribing",
    "researching": "Researching",
    "double-checking": "Double-checking",
    "translating": "Translating",
    "converting-script": "Converting Chinese script",
    "verifying-names": "Verifying names",
    "finalizing": "Saving subtitles",
    "done": "Done",
    "cancelled": "Stopped",
}


def plan_stages(has_title: bool, wants_translation: bool, research_enabled: bool = True,
                review_mode: str = "full", *, embedded: bool = False,
                audio_preprocessing: bool = True, convert_script: bool = False) -> list[str]:
    """Only user-visible work contributes a step. File checks still gate completion."""
    if embedded:
        stages = ["reading-subtitles"]
    else:
        stages = ["extracting"]
        if audio_preprocessing:
            stages.append("preprocessing")
        stages.append("transcribing")
    if research_enabled and has_title:
        stages.append("researching")
    if convert_script:
        stages.append("converting-script")
    elif wants_translation:
        stages.append("translating")
        # Names can be checked against source pages even without a series title.
        if research_enabled:
            stages.append("verifying-names")
    if review_mode != "off":
        stages.append("double-checking")
    return stages


def work_weights(review_mode: str, translated: bool) -> dict[str, float]:
    """Relative effort, not an ETA. Full bilingual review compares twice."""
    return {
        "reading-subtitles": 1, "extracting": 5, "preprocessing": 2,
        "transcribing": 20, "researching": 8,
        "translating": 30, "verifying-names": 22, "converting-script": 1,
        "double-checking": (40 if translated else 20) if review_mode == "full" else 12,
    }


def stage_weights(stages, review_mode, history):
    """Blend recent local stage proportions with a starting estimate for this plan."""
    initial = work_weights(review_mode, "translating" in stages or "converting-script" in stages)
    total = sum(initial[k] for k in stages)
    samples = []
    for times in history:
        if not isinstance(times, dict) or not all(
            type(times.get(k)) in (int, float) and isfinite(times[k]) and times[k] >= 0 for k in stages
        ):
            continue
        elapsed = sum(times[k] for k in stages)
        if elapsed > 0:
            samples.append({k: times[k] / elapsed for k in stages})
    # A single unusually slow call should not set the progress of later jobs.
    if len(samples) < 3:
        return initial
    return {k: (initial[k] + len(samples) * total * median(x[k] for x in samples)) / (1 + len(samples))
            for k in stages}


def percent_for(stages: list[str], stage: str, fraction: float = 0.0, *, weights=None) -> float:
    """Normalize over only the planned stages. Unweighted callers use equal shares."""
    if stage == "done":
        return 100.0
    if stage == "finalizing":
        return 99.9
    if stage == "uploaded" or stage not in stages or not stages:
        return 0.0
    fraction = min(max(fraction, 0.0), 1.0)
    index = stages.index(stage)
    shares = [(weights or {}).get(name, 1) for name in stages]
    percent = (sum(shares[:index]) + fraction * shares[index]) / sum(shares) * 100.0
    return min(99.9, round(percent, 1))
