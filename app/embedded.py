"""Read text subtitle streams from a local container without running the speech pipeline."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import subprocess
from pathlib import Path
from threading import Timer

from . import cancellation
from .audio import _MEDIA_FLAGS, _video_dimensions
from .languages import LANGUAGES, normalize_requested_spoken

# Restrict the input to local media demuxers. Exclude playlists and scripts.
_INPUT_OPTIONS = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts,"
                         "mp3,wav,aac,flac,ogg",
]
_TEXT_CODECS = {
    "ass", "ssa", "subrip", "srt", "mov_text", "webvtt", "text", "microdvd",
    "jacosub", "mpl2", "pjs", "realtext", "sami", "stl", "subviewer", "subviewer1", "vplayer",
}
# Matroska and MP4 commonly store ISO 639-2/B or 639-2/T, while the UI uses short codes.
_ISO = {
    "eng": "en", "chi": "zh", "zho": "zh", "cmn": "zh", "jpn": "ja", "kor": "ko",
    "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es", "ita": "it",
    "por": "pt", "rus": "ru", "ara": "ar", "hin": "hi", "tha": "th", "vie": "vi",
    "ind": "id", "may": "ms", "msa": "ms", "tur": "tr", "dut": "nl", "nld": "nl", "pol": "pl",
    "cht": "zh-Hant", "chs": "zh-Hans",
}
_LABELS = {
    **{name.casefold(): code for code, name in LANGUAGES.items()},
    "italiano": "it", "español": "es", "deutsch": "de", "français": "fr",
    "português": "pt", "nederlands": "nl", "русский": "ru", "polski": "pl",
    "türkçe": "tr", "tiếng việt": "vi", "العربية": "ar", "ไทย": "th",
}
_MAX_TEXT_BYTES = 16 * 1024 * 1024
_MAX_CUES = 50_000
_MAX_LINE = 12_000


class EmbeddedError(RuntimeError):
    """The selected media or track could not be used as a subtitle source."""


def _read(args: list[str], limit: int, timeout: int) -> str:
    """Bound both the time spent scanning a damaged file and the captured metadata/text."""
    cancellation.check()
    try:
        with subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=_MEDIA_FLAGS,
        ) as proc, cancellation.interruptible(proc.kill):
            timer = Timer(timeout, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                output = proc.stdout.read(limit + 1)
                if len(output) > limit:
                    proc.kill()
                    raise EmbeddedError("Subtitle data exceeds the supported size.")
                if proc.wait() != 0:
                    raise EmbeddedError("Could not read subtitles from this file. Try another track or transcribe the audio.")
            finally:
                timer.cancel()
    except FileNotFoundError as exc:
        raise EmbeddedError(f"{args[0]} is not installed.") from exc
    except OSError as exc:
        raise EmbeddedError("Could not open the file to read subtitles.") from exc
    return output.decode("utf-8-sig", errors="replace")


def _language(tag: str, title: str) -> str | None:
    raw = tag.strip().casefold().replace("_", "-")
    base, *parts = raw.split("-")
    code = _ISO.get(base) or normalize_requested_spoken(base)
    if code == "zh":
        for part in parts:
            if part in {"hant", "hk", "tw", "mo"}:
                return "zh-Hant"
            if part in {"hans", "cn", "sg"}:
                return "zh-Hans"
    elif code:
        return code
    # Only use an explicit track label. A bilingual or ambiguous label should stay editable.
    folded = title.casefold()
    if folded in _ISO:
        return _ISO[folded]
    matches = {c for name, c in _LABELS.items() if re.search(rf"\b{re.escape(name)}\b", folded)}
    if re.search(r"繁[體体中]|\b(?:cht|hant|traditional)\b", folded):
        matches.add("zh-Hant")
    if re.search(r"[简簡][体體中]|\b(?:chs|hans|simplified)\b", folded):
        matches.add("zh-Hans")
    if "日本語" in folded:
        matches.add("ja")
    if "한국어" in folded:
        matches.add("ko")
    if not matches.intersection({"zh-Hans", "zh-Hant"}) and (
        "中文" in folded or re.search(r"\b(?:chinese|mandarin)\b", folded)
    ):
        matches.add("zh")
    return matches.pop() if len(matches) == 1 else code or None


def _track(stream: dict) -> dict:
    tags = stream.get("tags") or {}
    title = " ".join((tags.get("title") or tags.get("handler_name") or "").split())[:160]
    if title.casefold() in {"subtitlehandler", "subtithandler", "texthandler"}:
        title = ""
    code = _language(tags.get("language_ietf") or tags.get("language") or "", title)
    codec = stream.get("codec_name") or "unknown"
    disposition = stream.get("disposition") or {}
    return {
        "index": stream["index"], "codec": codec, "title": title or None,
        "language": code, "language_name": "Chinese" if code == "zh" else LANGUAGES.get(code),
        "default": bool(disposition.get("default")), "forced": bool(disposition.get("forced")),
        "hearing_impaired": bool(disposition.get("hearing_impaired")), "supported": codec in _TEXT_CODECS,
    }


def _audio_track(stream: dict) -> dict:
    """Keep the container's absolute stream index even for untagged and duplicate languages."""
    track = _track(stream)
    if (track["title"] or "").casefold() in {"soundhandler", "audiohandler"}:
        track["title"] = None
    disposition = stream.get("disposition") or {}
    return {
        **{key: track[key] for key in ("index", "codec", "title", "language", "language_name", "default")},
        "channels": stream.get("channels"),
        "channel_layout": stream.get("channel_layout"),
        "commentary": bool(disposition.get("comment")),
    }


def probe_subtitles(path: Path) -> dict:
    """Return absolute stream IDs, including image subtitles that cannot be used as text."""
    try:
        path = path.resolve(strict=True)
        stat = path.stat()
    except OSError as exc:
        raise EmbeddedError("The selected media is unavailable.") from exc
    fields = (
        "format=duration:stream=index,codec_type,codec_name,width,height,channels,channel_layout"
        ":stream_disposition=attached_pic,default,forced,hearing_impaired,comment"
        ":stream_tags=title,language,language_ietf,handler_name,rotate:stream_side_data=rotation"
    )
    data = _read(
        ["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", *_INPUT_OPTIONS, "-i", str(path)],
        1024 * 1024, 20,
    )
    try:
        info = json.loads(data)
        tracks = [_track(s) for s in info["streams"] if s.get("codec_type") == "subtitle"]
        audio_tracks = [_audio_track(s) for s in info["streams"] if s.get("codec_type") == "audio"]
        dimensions = _video_dimensions(info)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise EmbeddedError("Could not read subtitle track information.") from exc
    try:
        duration = float((info.get("format") or {}).get("duration") or 0)
    except (ValueError, TypeError):
        duration = 0
    identity = [str(path), stat.st_size, stat.st_mtime_ns, tracks]
    return {
        "tracks": tracks, "audio_tracks": audio_tracks,
        "fingerprint": hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
        "duration": duration if math.isfinite(duration) and duration > 0 else None,
        "width": dimensions.get("width"), "height": dimensions.get("height"),
    }


def selected_audio_track(info: dict, index: int, fingerprint: str | None = None) -> dict:
    if fingerprint is not None and fingerprint != info["fingerprint"]:
        raise EmbeddedError("This file changed. Choose it again to confirm the audio track.")
    track = next((t for t in info["audio_tracks"] if t["index"] == index), None)
    if track is None:
        raise EmbeddedError("That audio track is no longer available. Choose the file again.")
    return track


def selected_track(info: dict, index: int, fingerprint: str | None = None) -> dict:
    if fingerprint is not None and fingerprint != info["fingerprint"]:
        raise EmbeddedError("This file changed. Choose it again to confirm the subtitle track.")
    track = next((t for t in info["tracks"] if t["index"] == index), None)
    if track is None:
        raise EmbeddedError("That subtitle track is no longer available. Choose the file again.")
    if not track["supported"]:
        raise EmbeddedError("This track has no supported text. Choose a text track or transcribe the audio.")
    return track


_STAMP = r"(\d{1,6}):([0-5]\d):([0-5]\d)[,.](\d{3})"
_HEADER = re.compile(rf"(?m)^\d+\n{_STAMP} --> {_STAMP}[^\n]*\n")
# Remove presentation instructions, keeping dialogue such as "a < b", "<3" and "[music]".
_STYLE = re.compile(r"\{\\[^{}]*\}|</?(?:b|u|i|s|font|ruby|rt|c|v|lang)\b[^<>]*>|<!--.*?-->", re.I)
_COORDINATE = re.compile(r"-?\d+(?:\.\d+)?")


def _drawing(text: str) -> bool:
    """FFmpeg drops ASS drawing markers but can leave a vector path as dialogue."""
    if not text.startswith(("m ", "n ")):
        return False
    tokens = text.split()
    if len(tokens) < 6 or tokens[3] not in {"l", "b", "s", "n"}:
        return False
    commands = {"m", "n", "l", "b", "s", "p", "c"}
    return all(t in commands or _COORDINATE.fullmatch(t) for t in tokens)


def _milliseconds(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


def _parse_srt(body: str) -> list[dict]:
    """Project simultaneous ASS dialogue and signs onto one non-overlapping subtitle track."""
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    events = []
    headers = _HEADER.finditer(body)
    current = next(headers, None)
    while current:
        following = next(headers, None)
        raw = body[current.end():following.start() if following else len(body)]
        if len(raw) > _MAX_LINE or len(events) >= 2 * _MAX_CUES:
            raise EmbeddedError("This subtitle track is too large to edit safely.")
        text = " ".join(html.unescape(_STYLE.sub("", raw)).replace("\x00", "").split())
        stamp = current.groups()
        start, end = _milliseconds(*stamp[:4]), _milliseconds(*stamp[4:])
        if text and end > start and not _drawing(text):
            key = current.start()
            events.extend(((start, key, text), (end, key, None)))
        current = following

    active = {}
    previous = 0
    cues = []
    total = 0
    for time, key, line in sorted(events):
        if previous < time and active:
            # Keep each visible text for its exact interval, including nested overlaps.
            if len(active) > 128:
                raise EmbeddedError("Too many subtitle layers overlap. Choose a simpler text track.")
            value = " ".join(dict.fromkeys(active.values()))
            total += len(value)
            if total > _MAX_TEXT_BYTES or len(value) > _MAX_LINE or len(cues) >= _MAX_CUES:
                raise EmbeddedError("This subtitle track is too large to edit safely.")
            cues.append({"start": previous / 1000, "end": time / 1000, "text": value})
        if line is None:
            active.pop(key, None)
        else:
            active[key] = line
        previous = time
    if not cues:
        raise EmbeddedError("No readable timed text was found. Choose a different track or transcribe the audio.")
    return cues


def extract_subtitles(path: Path, index: int) -> list[dict]:
    """Decode only this absolute subtitle stream, relative to normal media playback time."""
    if type(index) is not int or index < 0:
        raise EmbeddedError("Invalid subtitle stream index.")
    body = _read(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", *_INPUT_OPTIONS,
         "-an", "-vn", "-dn", "-i", str(path.absolute()), "-map", f"0:{index}",
         "-an", "-vn", "-dn", "-c:s", "srt", "-f", "srt", "pipe:1"],
        _MAX_TEXT_BYTES, 300,
    )
    return _parse_srt(body)
