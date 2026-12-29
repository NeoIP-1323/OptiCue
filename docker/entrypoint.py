"""Container-only setup for host model endpoints and the existing named volume."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
from urllib.parse import urlsplit


USER_ID = 10001
HOST = "host.docker.internal"
DEFAULT_ENDPOINTS = {
    "SPEECH_URL": f"http://{HOST}:8101",
    "OLLAMA_URL": f"http://{HOST}:11434",
    "OPENAI_BASE_URL": f"http://{HOST}:1234/v1",
}


def endpoint(name: str) -> str:
    """Only translate desktop loopback settings. Explicit Docker URLs win."""
    override = os.environ.get("DOCKER_" + name, "").strip()
    if override:
        return override
    value = os.environ.get(name, "").strip() or DEFAULT_ENDPOINTS[name]
    url = urlsplit(value)
    if url.hostname not in {"127.0.0.1", "::1", "localhost"}:
        return value
    auth, separator, _ = url.netloc.rpartition("@")
    port = f":{url.port}" if url.port is not None else ""
    return url._replace(netloc=auth + separator + HOST + port).geturl()


def legacy_paths(data: Path):
    """Only writable app paths in a legacy Docker volume. Never traverse links."""
    for name in ("subtitle.db", "subtitle.db-shm", "subtitle.db-wal", "subtitle.db-journal"):
        yield data / name
    knowledge = data / "knowledge"
    titles = knowledge / "titles"
    if not knowledge.is_symlink() and knowledge.is_dir():
        if not titles.is_symlink() and titles.is_dir():
            yield from titles.glob("*.json")
            yield titles
        yield knowledge
    jobs = data / "jobs"
    if not jobs.is_symlink() and jobs.is_dir():
        writable = {"audio.wav", "word_times.json", "monitor.json", "corrected.srt",
                    "corrected.vtt", "translated.srt", "translated.vtt"}
        for job in jobs.glob("job_*"):
            if job.is_symlink() or not job.is_dir():
                continue
            for path in job.iterdir():
                if path.name in writable or path.match("chunk_*.wav"):
                    yield path
            yield job
        yield jobs
    # The volume root is the completion marker. Future starts cost one stat.
    yield data


def prepare_volume(data: Path) -> None:
    if data.is_symlink() or data.stat().st_uid != 0:
        return
    for path in legacy_paths(data):
        try:
            metadata = path.lstat()
        except FileNotFoundError:
            continue
        if metadata.st_uid == 0 and (stat.S_ISDIR(metadata.st_mode) or
                                     (stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1)):
            os.chown(path, USER_ID, USER_ID, follow_symlinks=False)


def main() -> None:
    if os.getuid() == 0:
        if os.environ.get("SUBTITLE_NAMED_VOLUME") == "subtitle-data":
            prepare_volume(Path("/data"))
        os.setgroups([])
        os.setgid(USER_ID)
        os.setuid(USER_ID)
    for name in DEFAULT_ENDPOINTS:
        os.environ[name] = endpoint(name)
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
