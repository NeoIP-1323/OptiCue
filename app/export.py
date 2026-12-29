"""SRT and VTT export."""
from __future__ import annotations

from typing import Any


def _stamp(seconds: float, sep: str) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(cues: list[dict[str, Any]], key: str) -> str:
    blocks = []
    for n, c in enumerate(cues, start=1):
        blocks.append(f"{n}\n{_stamp(c['start'], ',')} --> {_stamp(c['end'], ',')}\n{c[key] or ''}")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def to_vtt(cues: list[dict[str, Any]], key: str) -> str:
    blocks = []
    for c in cues:
        blocks.append(f"{_stamp(c['start'], '.')} --> {_stamp(c['end'], '.')}\n{c[key] or ''}")
    return "WEBVTT\n\n" + "\n\n".join(blocks) + ("\n" if blocks else "")
