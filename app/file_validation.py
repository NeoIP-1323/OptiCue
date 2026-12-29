"""Validate the serialized artifact before publishing the job."""

import re
from .export import to_srt, to_vtt

_RANGE = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{3})")


def _millis(value):
    m = _RANGE.fullmatch(value)
    if not m:
        raise ValueError("Unparseable subtitle timestamp")
    h, m, s, ms = map(int, m.groups())
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def verified_exports(cues, translated, duration):
    files = {}
    for track in ("corrected", "translated") if translated else ("corrected",):
        key = track + "_text"
        for fmt, render in (("srt", to_srt), ("vtt", to_vtt)):
            body = render(cues, key)
            chunks = body.rstrip("\n").split("\n\n")
            if fmt == "vtt" and chunks.pop(0) != "WEBVTT":
                raise ValueError("Missing WEBVTT header")
            if len(chunks) != len(cues):
                raise ValueError(f"Export lost a subtitle in {track}.{fmt}")
            previous = 0
            for i, (chunk, c) in enumerate(zip(chunks, cues), 1):
                lines = chunk.split("\n")
                if c["id"] != i or (fmt == "srt" and int(lines.pop(0)) != i):
                    raise ValueError(f"Unexpected subtitle ID at {i}")
                a, b = map(_millis, lines.pop(0).split(" --> "))
                if not previous <= a < b <= int(duration * 1000 + 1e-6):
                    raise ValueError(f"Invalid exported timing on subtitle {i}")
                if (a, b) != (round(c["start"] * 1000), round(c["end"] * 1000)):
                    raise ValueError(f"Unexpected timing change at {i}")
                if not lines or not c[key].strip() or "\n".join(lines) != c[key]:
                    raise ValueError(f"Missing exported text at {i}")
                previous = b
            files[f"{track}.{fmt}"] = body
    return files
