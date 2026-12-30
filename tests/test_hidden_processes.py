"""Windows launch regressions, without starting any of the desktop services."""
import os
import subprocess
import sys
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

import pytest

import launcher
from app import audio, process_logs


@pytest.fixture
def service_job(monkeypatch):
    """Do not share names or handles with the desktop running on the test PC."""
    name = rf"Local\OptiCue.Tests.{uuid.uuid4()}"
    monkeypatch.setattr(process_logs, "SERVICE_JOB", name)
    with process_logs.service_lease(name):
        yield name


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
def test_service_logs_without_visible_console(tmp_path, monkeypatch, service_job):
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
def test_reader_outlives_launcher_and_rolls_while_desktop_owns_job(tmp_path, service_job):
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
launcher.process_logs.SERVICE_JOB = sys.argv[3]
launcher.start_hidden([sys.executable, '-c', sys.argv[2]], launcher.PROJECT, None, 'speech.log')
"""
    subprocess.run([sys._base_executable, "-c", setup, str(tmp_path), producer, service_job],
                   cwd=Path(launcher.__file__).resolve().parent, check=True, timeout=10,
                   creationflags=subprocess.CREATE_NO_WINDOW)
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


@pytest.mark.skipif(os.name != "nt", reason="Windows service ownership")
def test_closed_desktop_cannot_start_a_late_service(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "PROJECT", tmp_path)
    monkeypatch.setattr(process_logs, "SERVICE_JOB", rf"Local\OptiCue.Missing.{uuid.uuid4()}")
    probe = "from pathlib import Path; Path('should-not-run').touch()"
    child = launcher.start_hidden([sys.executable, "-c", probe], tmp_path, None, "probe.log")
    assert child.wait(timeout=10) != 0
    assert not (tmp_path / "should-not-run").exists()
    assert "startup failed" in (tmp_path / "logs/probe.log").read_text()


@pytest.mark.skipif(os.name != "nt", reason="Windows service ownership")
@pytest.mark.parametrize("forced,shared", [(False, True), (True, True), (True, False), (False, False)])
def test_last_desktop_stops_only_owned_service_trees(tmp_path, forced, shared):
    import _winapi

    name = rf"Local\OptiCue.Tests.{uuid.uuid4()}"
    # Use only short-lived dummy processes. The reader launches a service
    # which then spawns a child, like a local API starting FFmpeg.
    worker = """
import os, sys, subprocess, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'],
                         creationflags=subprocess.CREATE_NO_WINDOW)
print('started', os.getpid(), child.pid, flush=True)
time.sleep(25)
"""
    owner = """
import launcher, sys, time
from pathlib import Path
launcher.PROJECT = root = Path(sys.argv[1])
launcher.process_logs.SERVICE_JOB = sys.argv[2]
with launcher.process_logs.service_lease(sys.argv[2]):
    for i in range(2):
        proc = launcher.start_hidden([sys.argv[3], '-c', sys.argv[4]], root, None, f'probe{i}.log')
        (root / f'reader{i}').write_text(str(proc.pid))
    for i in range(400):
        if (root / 'close').exists():
            break
        time.sleep(.05)
"""
    external = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"],
                                creationflags=subprocess.CREATE_NO_WINDOW)
    app = subprocess.Popen([sys._base_executable, "-c", owner, str(tmp_path), name, sys.executable, worker],
                           cwd=Path(launcher.__file__).resolve().parent, creationflags=subprocess.CREATE_NO_WINDOW)
    handles = []
    try:
        for i in range(2):
            msg = wait_for_log(tmp_path / f"logs/probe{i}.log", "started")
            pids = [(tmp_path / f"reader{i}").read_text(), *msg.split("started ")[1].split()]
            assert len(pids) == 3
            handles.extend(_winapi.OpenProcess(0x00100000, False, int(pid)) for pid in pids)
        with process_logs.service_lease(name) if shared else nullcontext():
            if forced:
                app.kill()
            else:
                (tmp_path / "close").touch()
            app.wait(timeout=5)
            # The other desktop still has a lease, so all processes remain alive.
            if shared:
                assert all(_winapi.WaitForSingleObject(h, 50) == _winapi.WAIT_TIMEOUT for h in handles)
        assert all(_winapi.WaitForSingleObject(h, 3000) == _winapi.WAIT_OBJECT_0 for h in handles)
        assert external.poll() is None
    finally:
        for handle in handles:
            _winapi.CloseHandle(handle)
        for proc in (app, external):
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
