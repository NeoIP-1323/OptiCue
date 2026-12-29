"""Windows launch regressions, without starting any of the desktop services."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import launcher
from app import audio


def wait_for_log(path, marker):
    deadline = time.monotonic() + 8
    output = ""
    while time.monotonic() < deadline:
        try:
            # Do not open the 5 MiB fixture while the reader is renaming it.
            if path.stat().st_size < 4096:
                output = path.read_text(encoding="utf-8")
                if marker in output:
                    return output
        except FileNotFoundError:
            pass
        time.sleep(0.05)
    pytest.fail(f"Missing {marker!r} in {path}: {output[-200:]}")


@pytest.mark.skipif(os.name != "nt", reason="Windows console behavior")
def test_service_logs_without_visible_console(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "PROJECT", tmp_path)
    python = Path(sys.executable).with_name("python.exe")
    preferred = launcher.service_python(python)
    if python.with_name("pythonw.exe").is_file():
        assert preferred.name == "pythonw.exe"
    probe = """
import ctypes, sys
hwnd = ctypes.windll.kernel32.GetConsoleWindow()
assert not ctypes.windll.user32.IsWindowVisible(hwnd)
print('stdout works')
print('stderr works', file=sys.stderr)
"""
    for exe in {preferred, python}:
        log_name = exe.name + ".log"
        proc = launcher.start_hidden([str(exe), "-S", "-c", probe], tmp_path, None, log_name)
        status = proc.wait(timeout=10)
        output = wait_for_log(tmp_path / "logs" / log_name, "stderr works")
        assert status == 0, output
        assert "stdout works" in output and "stderr works" in output
        assert not (tmp_path / log_name).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows console behavior")
def test_reader_outlives_launcher_and_rolls_during_service(tmp_path):
    log = tmp_path / "logs" / "speech.log"
    # The inherited pipe carries both output streams past launcher exit.
    producer = """
import sys, time
from pathlib import Path
for i in range(120):
    if Path("continue").exists():
        break
    time.sleep(0.05)
else:
    raise SystemExit(1)
print('OPENAI_API_KEY=unsafe-value')
print('字幕 service')
print('finished', file=sys.stderr)
"""
    setup = """
import sys
from pathlib import Path
import launcher
launcher.PROJECT = Path(sys.argv[1])
launcher.start_hidden([sys.executable, '-c', sys.argv[2]], launcher.PROJECT, None, 'speech.log')
"""
    subprocess.run([sys.executable, "-c", setup, str(tmp_path), producer],
                   cwd=Path(launcher.__file__).resolve().parent, check=True, timeout=10)
    log.parent.mkdir(exist_ok=True)
    log.write_bytes(b"a" * (5 * 1024 * 1024))
    (tmp_path / "continue").touch()
    output = wait_for_log(log, "finished")
    assert "字幕 service" in output
    assert "unsafe-value" not in output
    assert (log.parent / "speech.log.1").stat().st_size == 5 * 1024 * 1024


@pytest.mark.skipif(os.name != "nt", reason="Windows legacy UI")
def test_legacy_desktop_uses_same_logs(tmp_path, monkeypatch):
    import desktop_app

    monkeypatch.setattr(launcher, "PROJECT", tmp_path)
    monkeypatch.setattr(desktop_app, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(desktop_app.faulthandler, "enable", lambda **kwargs: None)
    launcher.log("Starting")
    desktop_app._close_log("Closing")
    with desktop_app._enable_crash_log() as crash:
        crash.write(b"trace")
    output = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
    assert " Starting\n" in output and output.endswith(" Closing\n")
    assert (tmp_path / "logs" / "desktop.crash.log").read_bytes() == b"trace"
    assert {p.name for p in tmp_path.iterdir()} == {"logs"}


def test_media_tools_stay_hidden_and_report_progress(sample_video, tmp_path, monkeypatch):
    calls = []
    popen = subprocess.Popen

    def launch(cmd, **kwargs):
        calls.append((cmd[0], kwargs.get("creationflags"), kwargs.get("stdin")))
        return popen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    updates = []
    wav = audio.extract_audio(sample_video, tmp_path / "audio.wav", updates.append)
    assert updates and updates[-1] == 1.0
    chunk = audio.cut_chunk(wav, 0, 1, tmp_path / "chunk.wav")
    assert audio.wav_duration(chunk) == pytest.approx(1.0, abs=0.01)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    assert calls == [(tool, flags, subprocess.DEVNULL) for tool in ("ffprobe", "ffmpeg", "ffmpeg")]


@pytest.mark.skipif(os.name != "nt", reason="Windows legacy UI")
def test_shutdown_leaves_tray_server_and_checks_only_requested_pids(monkeypatch):
    import desktop_app

    listeners = iter([{11434: {11}, 8000: {15}}, {11434: {11}, 8000: {18}}])
    monkeypatch.setattr(desktop_app, "_listening_pids", lambda: next(listeners))
    monkeypatch.setattr(desktop_app, "_process_table", lambda: {
        10: (1, "Ollama App.exe", ""),
        11: (10, "ollama.exe", "ollama.exe serve"),
        15: (1, "pythonw.exe", "pythonw.exe -m uvicorn app.main:app"),
    })
    calls = []
    monkeypatch.setattr(desktop_app, "_run_hidden", calls.append)
    monkeypatch.setattr(desktop_app, "_close_log", lambda message: None)
    notes = desktop_app.stop_required_services()
    assert calls == [["taskkill", "/PID", "15", "/T", "/F"]]
    assert any("tray app" in note for note in notes)
    assert any("Stopped" in note and "pid 15" in note for note in notes)
