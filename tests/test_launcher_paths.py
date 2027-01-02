"""Exercise Windows dependency discovery without opening the UI or starting servers."""
import os
from pathlib import Path

import pytest

import launcher


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "OptiCue 測試"
    root.mkdir()
    monkeypatch.setattr(launcher, "PROJECT", root)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("PATH", str(tmp_path / "tools"))
    for key in ("OPTICUE_COHERE_PYTHON", "OPTICUE_OLLAMA_EXE", "OPTICUE_FFMPEG_BIN"):
        monkeypatch.delenv(key, raising=False)
    return root


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def test_speech_prefers_project_then_legacy_profile_and_obeys_override(project, monkeypatch):
    legacy = executable(project.parent / "profile/cohere-transcribe-test/.venv/Scripts/python.exe")
    assert launcher.find_cohere() == legacy
    local = executable(project / ".venv-cohere/Scripts/python.exe")
    assert launcher.find_cohere() == local
    windowless = executable(local.with_name("pythonw.exe"))
    assert launcher.find_cohere() == windowless
    monkeypatch.setenv("OPTICUE_COHERE_PYTHON", str(legacy))
    assert launcher.find_cohere() == legacy
    monkeypatch.setenv("OPTICUE_COHERE_PYTHON", "absent.exe")
    assert launcher.find_cohere() is None


def test_ollama_discovers_path_and_current_user_before_override(project, monkeypatch):
    portable = executable(project.parent / "tools/ollama.exe")
    assert launcher.find_ollama() == portable
    installed = executable(project.parent / "local/Programs/Ollama/ollama.exe")
    assert launcher.find_ollama() == installed
    bundled = executable(project / "ollama/ollama.exe")
    assert launcher.find_ollama() == bundled
    custom = executable(project / "custom tools/ollama.exe")
    monkeypatch.setenv("OPTICUE_OLLAMA_EXE", "custom tools/ollama.exe")
    assert launcher.find_ollama() == custom
    monkeypatch.setenv("OPTICUE_OLLAMA_EXE", "absent.exe")
    assert launcher.find_ollama() is None


def test_ffmpeg_requires_matching_pair_and_only_changes_child_path(project, monkeypatch):
    tools = project.parent / "tools"
    local = project / "ffmpeg/bin"
    executable(tools / "ffmpeg.exe")
    executable(tools / "ffprobe.exe")
    executable(local / "ffmpeg.exe")
    assert launcher.find_ffmpeg_bin() == tools
    executable(local / "ffprobe.exe")
    assert launcher.find_ffmpeg_bin() == local
    spawned = []
    monkeypatch.setattr(launcher, "API_PYTHON", executable(project / "python.exe"))
    monkeypatch.setattr(launcher, "port_open", lambda _: False)
    monkeypatch.setattr(launcher, "wait_until", lambda *_: True)
    monkeypatch.setattr(launcher, "start_hidden", lambda args, cwd, env, log: spawned.append(env))
    assert launcher.ensure_api() is None
    assert spawned[0]["PATH"].split(os.pathsep)[0] == str(local)
    assert os.environ["PATH"] == str(tools)
    monkeypatch.setenv("OPTICUE_FFMPEG_BIN", "absent")
    assert "OPTICUE_FFMPEG_BIN" in launcher.ensure_api()
    assert len(spawned) == 1


def test_a_different_language_model_does_not_block_startup(project, monkeypatch):
    monkeypatch.setattr(launcher, "port_open", lambda _: True)
    monkeypatch.setattr(launcher, "wait_until", lambda *_: True)
    monkeypatch.setattr(launcher, "ollama_has_model", lambda: False)
    assert launcher.ensure_ollama() is None


def test_running_services_need_no_local_executables(project, monkeypatch):
    monkeypatch.setattr(launcher, "port_open", lambda _: True)
    monkeypatch.setattr(launcher, "wait_until", lambda *_: True)
    monkeypatch.setattr(launcher, "ollama_has_model", lambda: True)
    monkeypatch.setattr(launcher, "start_hidden", lambda *_: pytest.fail("unexpected service launch"))
    monkeypatch.setenv("OPTICUE_FFMPEG_BIN", "absent")
    assert launcher.ensure_ollama() is None
    assert launcher.ensure_speech() is None
    assert launcher.ensure_api() is None
