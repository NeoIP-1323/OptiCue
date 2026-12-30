"""Audio extraction and chunking with ffmpeg."""
from __future__ import annotations

import array
import itertools
import json
import logging
import math
import operator
import shutil
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Iterator

from . import cancellation

# A console-free desktop process can otherwise spawn a new window for each
# FFprobe or FFmpeg call. Passing zero keeps the normal behavior on Linux.
_MEDIA_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOG = logging.getLogger(__name__)
_STALL_SECONDS = 120.0


class AudioError(RuntimeError):
    pass


class AudioStall(AudioError):
    """An extractor stopped advancing. Do not retry the same media as a mix error."""


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        if cancellation.active():
            cancellation.check()
            with subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=_MEDIA_FLAGS,
            ) as proc, cancellation.interruptible(proc.kill):
                try:
                    stdout, stderr = proc.communicate(timeout=120)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise
                return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
        return subprocess.run(
            cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
            encoding="utf-8", errors="replace", creationflags=_MEDIA_FLAGS, timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"{cmd[0]} timed out. Check the media and retry.") from exc
    except FileNotFoundError as exc:
        raise AudioError(f"{cmd[0]} is not installed") from exc


def _dialogue_mix(media: Path, info: dict, duration: float, work: Path) -> list[str]:
    """Use a named centre only on an unambiguous, speech-bearing surround track."""
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if len(audio) > 1:
        audio = [s for s in audio if (s.get("disposition") or {}).get("default")]
    if len(audio) != 1 or not duration:
        return []
    stream = audio[0]
    layout = stream.get("channel_layout")
    index = stream.get("index")
    if layout not in {"3.0", "3.1", "5.0", "5.0(side)", "5.1", "5.1(side)", "7.1"} or not isinstance(index, int):
        return []
    from .dialogue import speech_regions

    # Some surround masters have an empty centre or only music there. Test
    # short excerpts before committing to a mix. Keep both front sides audible.
    mapping = ["-map", f"0:{index}"]
    try:
        with TemporaryDirectory(dir=work) as tmp:
            sample = Path(tmp) / "centre.wav"
            for fraction in ((0.0,) if duration <= 15 else (0.25, 0.55, 0.8)):
                proc = _run([
                    "ffmpeg", "-y", "-v", "error", "-ss", f"{duration * fraction:.3f}",
                    "-i", str(media), "-t", "12", *mapping, "-af", "pan=mono|c0=FC",
                    "-ar", "16000", "-c:a", "pcm_s16le", str(sample),
                ])
                if proc.returncode:
                    break
                regions = speech_regions(sample)
                if regions is None:
                    break
                if sum(b - a for a, b in regions) >= 1:
                    return [*mapping, "-af", "pan=mono|c0=0.8*FC+0.1*FL+0.1*FR"]
    except (AudioError, OSError):
        _LOG.info("Centre channel sample unavailable, using normal downmix")
    return []


def extract_audio(
    media: Path,
    out_wav: Path,
    progress: Callable[[float], None] | None = None,
    *,
    metadata: dict | None = None,
    audio_preprocessing: bool = True,
    audio_stream: int | None = None,
    inspected: dict | None = None,
) -> Path:
    """Extract a mono 16 kHz PCM WAV track from a video or audio file."""
    if shutil.which("ffmpeg") is None:
        raise AudioError("ffmpeg is not installed")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    duration = 0.0
    info = {}
    if inspected is not None:
        # Reuse the queue's just-validated stream inventory on the selected path.
        duration = inspected["duration"] or 0.0
        info["streams"] = [dict(track, codec_type="audio") for track in inspected["audio_tracks"]]
        if metadata is not None:
            metadata.update({k: inspected[k] for k in ("width", "height") if inspected.get(k)})
    elif shutil.which("ffprobe"):
        try:
            info = probe(media)
            if metadata is not None:
                metadata.update(_video_dimensions(info))
            duration = float((info.get("format") or {}).get("duration") or 0.0)
        except (AudioError, TypeError, ValueError):
            duration = 0.0
        if not math.isfinite(duration) or duration <= 0:
            _LOG.warning("FFprobe duration unavailable, using extracted audio duration")
            duration = 0.0
    if metadata is not None and duration:
        metadata.update(duration=duration, duration_source="container")
    mapping = []
    if audio_stream is not None:
        if type(audio_stream) is not int or audio_stream < 0:
            raise AudioError("Invalid audio stream index.")
        # Never let FFmpeg pick another language or commentary when the centre
        # channel is unsuitable, preprocessing is off or the filter fails.
        mapping = ["-map", f"0:{audio_stream}"]
        if "streams" in info:
            streams = [s for s in info["streams"] if s.get("codec_type") == "audio" and s.get("index") == audio_stream]
            if not streams:
                raise AudioError("The selected audio track is unavailable. Choose the file again.")
            info = {**info, "streams": streams}
    mix = _dialogue_mix(media, info, duration, out_wav.parent) if audio_preprocessing else []
    try:
        _extract_pcm(media, out_wav, progress, duration, mix or mapping)
    except AudioStall:
        raise
    except AudioError:
        if not mix:
            raise
        _LOG.warning("Dialogue mix failed, retrying with automatic downmix")
        mix = []
        _extract_pcm(media, out_wav, progress, duration, mapping)
    if metadata is not None:
        if audio_stream is not None:
            metadata["audio_stream"] = audio_stream
        if mix:
            metadata.update(audio_mix="dialogue", audio_stream=int(mix[1].split(":")[1]))
        if not duration:
            metadata.update(duration=wav_duration(out_wav), duration_source="wav")
    if progress is not None:
        progress(1.0)
    return out_wav


def _extract_pcm(media, out_wav, progress, duration, mix):
    """Drain both pipes while watching actual media time, even for an unknown duration."""
    cancellation.check()
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
        "-i", str(media), "-vn", *mix, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_wav),
    ]
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, creationflags=_MEDIA_FLAGS,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise AudioError("ffmpeg is not installed") from exc

    latest = -1
    tail = bytearray()

    def drain_progress():
        nonlocal latest
        for row in proc.stdout:
            key, _, value = row.partition(b"=")
            if key in (b"out_time_us", b"out_time_ms"):
                try:
                    latest = max(latest, int(value))
                except ValueError:
                    continue

    def drain_errors():
        while block := proc.stderr.read(8192):
            tail.extend(block)
            del tail[:-4096]

    readers = [threading.Thread(target=drain, daemon=True) for drain in (drain_progress, drain_errors)]
    last_movement = time.monotonic()
    reported = -1
    try:
        for reader in readers:
            reader.start()
        while proc.poll() is None:
            cancellation.check()
            try:
                proc.wait(timeout=min(0.25, _STALL_SECONDS))
            except subprocess.TimeoutExpired:
                position = latest
                if position > reported:
                    reported = position
                    last_movement = time.monotonic()
                    if progress and duration > 0:
                        progress(min(0.99, position / 1_000_000 / duration))
                elif time.monotonic() - last_movement >= _STALL_SECONDS:
                    raise AudioStall(
                        f"Audio extraction stopped advancing for {_STALL_SECONDS:g} seconds. "
                        "Check the selected track and media file before retrying."
                    )
    finally:
        # Also reap our child if a database progress callback raises.
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for reader in readers:
            if reader.ident is not None:
                reader.join()
        proc.stdout.close()
        proc.stderr.close()
    if proc.returncode != 0 or not out_wav.is_file():
        detail = tail.decode("utf-8", errors="replace").strip()[-500:]
        raise AudioError("ffmpeg could not extract audio: " + (detail or "unknown error"))


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate() or 1)


def _levels(wav: wave.Wave_read, win: int, end: int) -> Iterator[float]:
    """Stream dBFS for short frames of the extracted mono PCM audio."""
    if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
        raise AudioError("Expected mono 16-bit PCM audio")
    while wav.tell() < end:
        cancellation.check()
        samples = array.array("h", wav.readframes(min(win, end - wav.tell())))
        if not samples:
            raise AudioError("Truncated WAV data")
        if sys.byteorder != "little":
            samples.byteswap()
        rms = math.sqrt(sum(map(operator.mul, samples, samples)) / len(samples))
        yield 20.0 * math.log10(max(rms, 1.0) / 32768.0)


def _silence_threshold(levels: list[float], default: float) -> float:
    """Adapt to quiet tracks without treating the loudest speech as silence."""
    ordered = sorted(levels)
    loud = ordered[int((len(ordered) - 1) * 0.90)]
    noise = ordered[int((len(ordered) - 1) * 0.15)]
    if loud > default or loud <= 20.0 * math.log10(1.0 / 32768):
        return default
    if loud - noise < 4:
        return min(default, loud - 3)
    return noise + 0.45 * (loud - noise)


def plan_chunks(
    path: Path, chunk_seconds: float, *, weak_boundaries: set[float] | None = None,
) -> list[tuple[float, float]]:
    """Look only near candidate cuts, favouring sustained quiet over a single trough."""
    if not math.isfinite(chunk_seconds) or chunk_seconds <= 0:
        raise AudioError("Speech chunk duration must be positive and finite")
    with wave.open(str(path), "rb") as wav:
        rate, frames = wav.getframerate(), wav.getnframes()
        step = max(1, round(chunk_seconds * rate))
        win = max(1, round(rate * 0.05))
        radius = min(5 * rate, step // 4)
        cuts = [0]
        while frames - cuts[-1] > step * 1.25:
            target = cuts[-1] + step
            lo = target - radius
            wav.setpos(lo)
            levels = list(_levels(wav, win, min(frames, target + radius + win)))
            def score(i: int) -> tuple[float, int]:
                return max(levels[i-1:i+2]), abs(lo + i * win - target)

            if len(levels) >= 3:
                best = min(range(1, len(levels) - 1), key=score)
                quiet = score(best)[0] < _silence_threshold(levels, -35.0)
                cut = lo + best * win if quiet else target
            else:
                cut, quiet = target, False
            if not quiet and weak_boundaries is not None:
                weak_boundaries.add(cut / rate)
            cuts.append(cut)
        cuts.append(frames)
        return [(a / rate, b / rate) for a, b in zip(cuts, cuts[1:])]


def cut_chunk(path: Path, start: float, end: float, out: Path) -> Path:
    proc = _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(path),
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out),
    ])
    if proc.returncode != 0 or not out.is_file():
        raise AudioError("ffmpeg could not cut audio chunk: " + proc.stderr.strip()[-300:])
    return out


def probe(media: Path) -> dict:
    fields = ("format=duration:stream=index,codec_type,width,height,channel_layout:stream_disposition=attached_pic,default"
              ":stream_tags=rotate:stream_side_data=rotation")
    proc = _run(["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", str(media)])
    if proc.returncode != 0:
        return {}
    try:
        info = json.loads(proc.stdout)
        return info if isinstance(info, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _video_dimensions(info: dict) -> dict[str, int]:
    """Use the displayed video orientation and ignore container cover art."""
    for stream in info.get("streams") or ():
        if stream.get("codec_type") != "video" or (stream.get("disposition") or {}).get("attached_pic"):
            continue
        try:
            width, height = int(stream["width"]), int(stream["height"])
            if min(width, height) <= 0:
                continue
            rotation = next((item["rotation"] for item in stream.get("side_data_list") or ()
                             if "rotation" in item), (stream.get("tags") or {}).get("rotate", 0))
            if round(float(rotation)) % 180 == 90:
                width, height = height, width
            return {"width": width, "height": height}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return {}


def speech_segments(path: Path, min_silence: float = 0.7, frame_seconds: float = 0.05, silence_db: float = -35.0) -> list[tuple[float, float]]:
    """Return speech intervals separated by silence of at least min_silence seconds.

    Forced-aligner timestamps can drift on a long chunk, so sentence pauses in the audio
    are a more reliable place to split subtitle cues.
    """
    segments: list[tuple[float, float]] = []
    with wave.open(str(path), "rb") as wav:
        rate, frames = wav.getframerate(), wav.getnframes()
        if not frames:
            return []
        duration = frames / rate
        win = max(1, round(rate * frame_seconds))
        levels = _levels(wav, win, frames)
        # Keep at most one minute of scalar levels, even for a feature film.
        block_size = max(1, round(60 * rate / win))
        min_frames = max(1, math.ceil(min_silence * rate / win))
        idx, quiet = 0, 0
        start = None
        while block := list(itertools.islice(levels, block_size)):
            threshold = _silence_threshold(block, silence_db) if silence_db == -35 else silence_db
            for level in block:
                if level < threshold:
                    quiet += 1
                    if start is not None and quiet >= min_frames:
                        end = (idx + 1 - quiet) * win / rate
                        if end - start >= 0.15:
                            segments.append((start, end))
                        start = None
                else:
                    if start is None:
                        start = idx * win / rate
                    quiet = 0
                idx += 1
        if start is not None:
            segments.append((start, duration))
    return segments or [(0.0, duration)]
