"""Job-local recovery. No result is shared between users, media or jobs."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from . import cancellation


def atomic_text(path: Path, body: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False, prefix=".writing-"
    ) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(body)
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def fingerprint(obj):
    # A round trip changes numeric cue keys to strings. Normalize before sorting.
    payload = json.loads(json.dumps(obj, ensure_ascii=False, default=str))
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_signature(media: Path) -> str:
    """Detect moved, replaced or edited inputs without rereading a multi-GB video."""
    path = media.resolve(strict=True)
    stat = path.stat()
    if not path.is_file() or not stat.st_size:
        raise ValueError("Media is missing or empty.")
    return fingerprint([str(path), stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino])


def verify_source(job: dict, media: Path) -> None:
    try:
        present = source_signature(media)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ValueError("The original media is unavailable. Reconnect the drive or choose the file again.") from exc
    if present != job.get("source_signature"):
        raise ValueError("The original file changed. Choose the file again to start a new job.")


class Recovery:
    def __init__(self, job, settings):
        media = Path(job["media_path"])
        # Recheck after any queue delay and before reusing or modifying saved work.
        if job.get("source_signature"):
            verify_source(job, media)
        info = media.stat()
        model = (
            settings.llm_provider,
            # Jobs created before model selection have no saved name.
            job.get("llm_model") or settings.llm_model,
            settings.llm_temperature,
            settings.openai_base_url,
            settings.ollama_url,
        )
        media_id = (str(media.resolve()), info.st_size, info.st_mtime_ns)
        knobs = {
            k: job.get(k)
            for k in (
                "title",
                "requested_spoken_language",
                "target_language",
                "research_enabled",
                "review_mode",
                "subtitle_stream",
                "subtitle_fingerprint",
            )
        }
        # Preserve the existing default checkpoint identity for interrupted jobs.
        if job.get("audio_stream") is not None:
            knobs.update(audio_stream=job["audio_stream"], audio_fingerprint=job.get("audio_fingerprint"))
        if job.get("subtitle_stream") is None and not job.get("audio_preprocessing", True):
            knobs["audio_preprocessing"] = False
        self.key = fingerprint(
            (
                2,  # Dialogue mixing, speech recovery and multilingual evidence changed.
                media_id,
                model,
                knobs,
                settings.window_size,
                settings.context_size,
                settings.speech_url,
                settings.speech_language,
                settings.speech_chunk_seconds,
                settings.lookup_backend,
                settings.max_agent_tool_calls,
                settings.max_line_chars,
                settings.max_cue_seconds,
                settings.phrase_pause_seconds,
                settings.min_cue_seconds,
                settings.max_reading_cps,
            )
        )
        self.root = settings.data_dir / "jobs" / job["job_id"] / "recovery"
        self.reused = 0
        self.active = True

    def load(self, name, depends=None):
        try:
            record = json.loads((self.root / (name + ".json")).read_text(encoding="utf-8"))
            if record["key"] == fingerprint([self.key, depends]) and record["digest"] == fingerprint(
                record["data"]
            ):
                self.reused += 1
                return record["data"]
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return None

    def save(self, name, data, depends=None):
        try:
            record = {"key": fingerprint([self.key, depends]), "digest": fingerprint(data), "data": data}
            atomic_text(self.root / (name + ".json"), json.dumps(record, ensure_ascii=False))
        except (ValueError, TypeError, OSError):
            self.active = False

    def complete(self):
        # Intermediate responses may contain dialogue. Keep only published data.
        try:
            for f in self.root.glob("*.json"):
                if f.name in {"audio.json", "voice-activity.json", "subtitles.json", "research.json", "names.json"} or f.name.startswith("batch-"):
                    f.unlink(missing_ok=True)
            if self.root.is_dir():
                self.root.rmdir()
            chunks = self.root.parent / "speech-checkpoints"
            if chunks.is_dir() and chunks.resolve() == chunks.absolute():
                for pattern in ("chunk_*.json", "repair_*.json"):
                    for path in chunks.glob(pattern):
                        path.unlink(missing_ok=True)
                chunks.rmdir()
        except OSError:
            pass


class ResumableModel:
    """Reuse successful responses for identical prompts on interrupted jobs."""

    def __init__(self, client, recovery):
        self.client = client
        self.recovery = recovery
        self.written = set()

    def __getattr__(self, key):
        return getattr(self.client, key)

    def chat(self, messages, **kwargs):
        cancellation.check()
        if not kwargs.get("json_mode") or kwargs.get("tools"):
            reply = self.client.chat(messages, **kwargs)
            cancellation.check()
            return reply
        name = "batch-" + fingerprint([messages, kwargs])
        if name not in self.written:
            reply = self.recovery.load(name)
            if reply is not None:
                self.written.add(name)
                return reply
        reply = self.client.chat(messages, **kwargs)
        cancellation.check()
        try:
            data = json.loads(reply.get("content", ""))
        except (TypeError, ValueError):
            return reply
        if isinstance(data, (list, dict)) and data:
            self.recovery.save(name, reply)
            self.written.add(name)
        return reply
