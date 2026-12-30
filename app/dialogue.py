"""Local speech activity for retry decisions. Never gate the initial transcript."""
from __future__ import annotations

import array
import logging
import math
import sys
import threading
import time
import wave
from functools import lru_cache
from pathlib import Path
from typing import Callable

from . import cancellation
_LOG = logging.getLogger(__name__)
_LOCK = threading.Lock()
_RATE = 16000


@lru_cache(maxsize=1)
def _detector():
    try:
        from silero_vad_lite import SileroVAD

        return SileroVAD(_RATE)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        # Also support older desktop environments and platforms without wheels.
        _LOG.info("Voice detection unavailable (%s), using pause-based retries", type(exc).__name__)
        return None


def _regions(scores, step: float, duration: float) -> list[tuple[float, float]]:
    """Require sustained activity, bridge short unvoiced sounds, pad word edges."""
    result = []
    start = end = None
    peak = 0.0
    for frame, score in enumerate(scores):
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("Invalid voice activity score")
        t = frame * step
        # Quiet, isolated calls under effects can barely cross the trigger.
        # Include the soft consonants around a peak, never a low peak alone.
        if score >= 0.20:
            if start is None:
                start = t
            end = t + step
            peak = max(peak, score)
        elif start is not None and t - end >= 0.24:
            if peak >= 0.55 and end - start >= 0.16:
                result.append((max(0.0, start - 0.10), min(duration, end + 0.10)))
            start = end = None
            peak = 0.0
    if start is not None and peak >= 0.55 and end - start >= 0.16:
        result.append((max(0.0, start - 0.10), min(duration, end + 0.10)))
    return result


def _scores(wav, model, progress=None):
    size = model.window_size_samples
    frames = wav.getnframes()
    report_after = 0.0
    while block := wav.readframes(size):
        cancellation.check()
        samples = array.array("h", block.ljust(size * 2, b"\0"))
        if sys.byteorder != "little":
            samples.byteswap()
        yield model.process(array.array("f", (v / 32768.0 for v in samples)))
        # Report real positions without committing a job update per 32 ms frame.
        if progress and wav.tell() < frames and time.monotonic() >= report_after:
            progress(wav.tell() / frames)
            report_after = time.monotonic() + 0.25


def speech_regions(
    path: Path, progress: Callable[[float], None] | None = None
) -> list[tuple[float, float]] | None:
    """Stream a mono PCM recording and return voiced intervals in seconds, or None on failure."""
    try:
        with wave.open(str(path), "rb") as wav, _LOCK:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, _RATE):
                return None
            model = _detector()
            if model is None:
                return None
            model.reset()
            regions = _regions(_scores(wav, model, progress), model.window_size_samples / _RATE,
                               wav.getnframes() / _RATE)
            return regions if wav.tell() == wav.getnframes() else None
    except (OSError, EOFError, RuntimeError, ValueError, wave.Error) as exc:
        _LOG.warning("Voice detection failed (%s), using pause-based retries", type(exc).__name__)
        return None
