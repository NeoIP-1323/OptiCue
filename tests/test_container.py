"""Test container startup without Docker, a real volume, or live model services."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


_spec = spec_from_file_location("subtitle_entrypoint", Path(__file__).parents[1] / "docker" / "entrypoint.py")
entrypoint = module_from_spec(_spec)
_spec.loader.exec_module(entrypoint)


@pytest.mark.parametrize("name,value,expected", [
    ("SPEECH_URL", "", "http://host.docker.internal:8101"),
    ("SPEECH_URL", "http://127.0.0.1:8100", "http://host.docker.internal:8100"),
    ("OLLAMA_URL", "http://localhost:11434", "http://host.docker.internal:11434"),
    ("OPENAI_BASE_URL", "http://[::1]:1234/v1", "http://host.docker.internal:1234/v1"),
    ("OPENAI_BASE_URL", "https://example.test/llm/v1", "https://example.test/llm/v1"),
])
def test_container_maps_only_loopback_and_honours_overrides(monkeypatch, name, value, expected):
    monkeypatch.setenv(name, value)
    monkeypatch.delenv("DOCKER_" + name, raising=False)
    assert entrypoint.endpoint(name) == expected
    monkeypatch.setenv("DOCKER_" + name, "http://other-service:9101")
    assert entrypoint.endpoint(name) == "http://other-service:9101"


def test_volume_upgrade_scope_excludes_uploads_and_unrelated_paths(tmp_path):
    data = tmp_path / "data"
    job = data / "jobs/job_test"
    titles = data / "knowledge/titles"
    for directory in [job, titles, data / "jobs/other"]:
        directory.mkdir(parents=True)
    for name in ["audio.wav", "monitor.json", "upload.mp4", "source_path.txt", "chunk_0010.wav"]:
        (job / name).touch()
    (titles / "title.json").touch()
    (titles / "other.txt").touch()
    (data / "subtitle.db").touch()
    (data / "jobs/other/audio.wav").touch()
    paths = [path for path in entrypoint.legacy_paths(data) if path.exists()]
    assert paths[-1] == data
    assert set(paths) == {
        data, data / "subtitle.db", data / "knowledge", titles, titles / "title.json",
        data / "jobs", job, job / "audio.wav", job / "monitor.json", job / "chunk_0010.wav",
    }


def test_container_drops_privileges_before_exec(monkeypatch):
    calls = []
    monkeypatch.setenv("SUBTITLE_NAMED_VOLUME", "subtitle-data")
    monkeypatch.setattr(entrypoint, "prepare_volume", lambda path: calls.append(("prepare", path)))
    monkeypatch.setattr(entrypoint.os, "getuid", lambda: 0, raising=False)
    for fn in ("setgroups", "setgid", "setuid"):
        monkeypatch.setattr(entrypoint.os, fn, lambda value, fn=fn: calls.append((fn, value)), raising=False)
    monkeypatch.setattr(entrypoint.os, "execvp", lambda cmd, args: calls.append((cmd, args)))
    monkeypatch.setattr(entrypoint.sys, "argv", ["entrypoint", "python", "-m", "uvicorn"])
    for key, value in entrypoint.DEFAULT_ENDPOINTS.items():
        monkeypatch.setenv(key, value)
    entrypoint.main()
    assert calls == [
        ("prepare", Path("/data")), ("setgroups", []), ("setgid", 10001), ("setuid", 10001),
        ("python", ["python", "-m", "uvicorn"]),
    ]
