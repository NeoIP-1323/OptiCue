"""One-click launcher for the OptiCue desktop app.

Starts, only when they are not already listening:
  1. Ollama background server: ollama.exe serve on 127.0.0.1:11434 (never ollama app.exe)
  2. Cohere speech server on 127.0.0.1:8101
  3. Subtitle API on 127.0.0.1:8000, with SPEECH_URL=http://127.0.0.1:8101 for that process only
Then opens the native desktop window, falling back to desktop_app.py.

Already running services are reused. Nothing is stopped or restarted.
.env is not modified.
Run with pythonw.exe so no console window stays open.
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from app import process_logs


def service_python(python: Path) -> Path:
    """Prefer the windowless venv interpreter, with a hidden console-binary fallback."""
    pythonw = python.with_name("pythonw.exe")
    return pythonw if pythonw.is_file() else python


PROJECT = Path(__file__).resolve().parent
PYTHONW = PROJECT / ".venv" / "Scripts" / "pythonw.exe"
API_PYTHON = service_python(PROJECT / ".venv" / "Scripts" / "python.exe")
TAURI_EXE = PROJECT / "OptiCue.exe"
TAURI_BUILD_EXE = PROJECT / "desktop" / "src-tauri" / "target" / "release" / "opticue-desktop.exe"
DESKTOP_APP = PROJECT / "desktop_app.py"
OLLAMA_MODEL = "gemma4:12b"
SPEECH_URL = "http://127.0.0.1:8101"

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
# Windows ignores CREATE_NO_WINDOW when DETACHED_PROCESS is also set.
START_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

MB_OK = 0x0
MB_ICONERROR = 0x10
MUTEX_NAME = "Local\\ITP4258_OptiCue_Launcher"


def _override(name: str) -> Path | None:
    """Launcher variables use project-relative or absolute paths, like services.rs."""
    value = os.environ.get(name, "").strip().strip('"')
    return PROJECT / value if value else None


def _path_dirs():
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if folder.is_absolute():
            yield folder


def find_cohere() -> Path | None:
    explicit = _override("OPTICUE_COHERE_PYTHON")
    if explicit:
        return explicit if explicit.is_file() else None
    environments = [PROJECT / ".venv-cohere"]
    if profile := os.environ.get("USERPROFILE"):
        environments.append(Path(profile) / "cohere-transcribe-test" / ".venv")
    for folder in environments:
        python = service_python(folder / "Scripts" / "python.exe")
        if python.is_file():
            return python
    return None


def find_ollama() -> Path | None:
    explicit = _override("OPTICUE_OLLAMA_EXE")
    if explicit:
        return explicit if explicit.is_file() else None
    bundled = PROJECT / "ollama" / "ollama.exe"
    if bundled.is_file():
        return bundled
    if local := os.environ.get("LOCALAPPDATA"):
        installed = Path(local) / "Programs" / "Ollama" / "ollama.exe"
        if installed.is_file():
            return installed
    return next((p for folder in _path_dirs() if (p := folder / "ollama.exe").is_file()), None)


def find_ffmpeg_bin() -> Path | None:
    explicit = _override("OPTICUE_FFMPEG_BIN")
    folders = [explicit] if explicit else [PROJECT / "ffmpeg" / "bin", *_path_dirs(), Path(r"C:\ffmpeg\bin")]
    return next((p for p in folders if (p / "ffmpeg.exe").is_file() and (p / "ffprobe.exe").is_file()), None)


def log(message: str) -> None:
    process_logs.append_log(PROJECT / "logs" / "launcher.log", message)


def show_error(message: str) -> None:
    log("ERROR " + message.replace("\n", " | "))
    ctypes.windll.user32.MessageBoxW(None, message, "OptiCue", MB_OK | MB_ICONERROR)


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def http_get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as res:
            return res.status, res.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, body
    except Exception:
        return 0, ""


def ollama_ready() -> bool:
    status, body = http_get("http://127.0.0.1:11434/")
    return status == 200 and "Ollama is running" in body


def ollama_has_model() -> bool:
    status, body = http_get("http://127.0.0.1:11434/api/tags")
    if status != 200:
        return False
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return False
    names = []
    for item in data.get("models") or []:
        names.append(str(item.get("name") or ""))
        names.append(str(item.get("model") or ""))
    return OLLAMA_MODEL in names


def speech_ready() -> bool:
    status, body = http_get("http://127.0.0.1:8101/health")
    if status != 200:
        return False
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return False
    return data.get("status") == "ok"


def api_ready() -> bool:
    status, body = http_get("http://127.0.0.1:8000/api/v1/health")
    if status != 200:
        return False
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return False
    return data.get("status") == "ok"


def start_hidden(args: list[str], cwd: Path, env: dict[str, str] | None, log_name: str) -> subprocess.Popen:
    out_path = PROJECT / "logs" / log_name
    child_env = dict(os.environ if env is None else env)
    child_env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    # Give the service only the pipe writer. The windowless reader can outlive
    # the launcher, and will close on its own at EOF even on a failed spawn.
    reader = subprocess.Popen(
        [str(service_python(Path(sys.executable))), "-I", "-S", "-u", process_logs.__file__, str(out_path)],
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=START_FLAGS,
        close_fds=True,
    )
    try:
        return subprocess.Popen(
            args,
            cwd=str(cwd),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=reader.stdin,
            stderr=subprocess.STDOUT,
            creationflags=START_FLAGS,
            close_fds=True,
        )
    finally:
        reader.stdin.close()
        # Reap readers for short-lived services without waiting on healthy servers.
        threading.Thread(target=reader.wait, name=f"log-{log_name}", daemon=True).start()


def wait_until(check, proc: subprocess.Popen | None, timeout: float, label: str) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        if proc is not None and proc.poll() is not None and not check():
            log(label + " process exited with code " + str(proc.returncode))
            return False
        time.sleep(0.5)
    return check()


def ensure_ollama() -> str | None:
    if port_open(11434):
        if not wait_until(ollama_ready, None, 20, "Ollama"):
            return "Ollama is listening on port 11434 but did not respond. The launcher did not start another copy."
        log("Ollama already running on 11434; reusing it.")
    else:
        ollama = find_ollama()
        if not ollama:
            return "Install Ollama or set OPTICUE_OLLAMA_EXE to the path of ollama.exe."
        log("Starting Ollama background server.")
        proc = start_hidden([str(ollama), "serve"], PROJECT, None, "ollama.log")
        if not wait_until(ollama_ready, proc, 60, "Ollama"):
            return "Ollama background server did not start on port 11434.\nSee logs/launcher.log and logs/ollama.log."
        log("Ollama background server is ready.")
    if not ollama_has_model():
        return "Ollama is running, but the model " + OLLAMA_MODEL + " is not installed.\nThe launcher does not download models."
    log("Ollama model " + OLLAMA_MODEL + " is available.")
    return None


def ensure_speech() -> str | None:
    if port_open(8101):
        if not wait_until(speech_ready, None, 30, "Cohere speech server"):
            return "Port 8101 is in use, but the Cohere speech server did not respond.\nThe launcher did not start another copy."
        log("Cohere speech server already running on 8101; reusing it.")
        return None
    cohere = find_cohere()
    if not cohere:
        return "Create .venv-cohere using requirements-speech.txt or set OPTICUE_COHERE_PYTHON to its Python executable."
    log("Starting Cohere speech server.")
    proc = start_hidden(
        [str(cohere), "-m", "speech_server.cohere_server"],
        PROJECT,
        None,
        "speech.log",
    )
    if not wait_until(speech_ready, proc, 120, "Cohere speech server"):
        return "Cohere speech server did not start on port 8101.\nSee logs/launcher.log and logs/speech.log."
    log("Cohere speech server is ready.")
    return None


def ensure_api() -> str | None:
    if port_open(8000):
        if not wait_until(api_ready, None, 30, "Subtitle API"):
            return "Port 8000 is in use, but the subtitle service did not respond.\nThe launcher did not start another copy."
        log("Subtitle API already running on 8000; reusing it.")
        return None
    if not API_PYTHON.is_file():
        return "Project Python was not found at:\n" + str(API_PYTHON)
    env = os.environ.copy()
    env["SPEECH_URL"] = SPEECH_URL
    ffmpeg = find_ffmpeg_bin()
    if ffmpeg:
        env["PATH"] = os.pathsep.join(filter(None, (str(ffmpeg), env.get("PATH"))))
    elif _override("OPTICUE_FFMPEG_BIN"):
        return "Set OPTICUE_FFMPEG_BIN to a folder containing both ffmpeg.exe and ffprobe.exe."
    log("Starting subtitle API with the local speech service.")
    proc = start_hidden(
        [str(API_PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        PROJECT,
        env,
        "api.log",
    )
    if not wait_until(api_ready, proc, 60, "Subtitle API"):
        return "Subtitle service did not start on port 8000.\nSee logs/launcher.log and logs/api.log."
    log("Subtitle API is ready.")
    return None


def open_desktop() -> str | None:
    for candidate in (TAURI_EXE, TAURI_BUILD_EXE):
        if candidate.is_file():
            subprocess.Popen(
                [str(candidate)],
                cwd=str(PROJECT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=START_FLAGS,
                close_fds=True,
            )
            log("Opened Tauri desktop window: " + str(candidate))
            return None
    if not PYTHONW.is_file() or not DESKTOP_APP.is_file():
        return "The desktop window program was not found."
    subprocess.Popen(
        [str(PYTHONW), str(DESKTOP_APP)],
        cwd=str(PROJECT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=START_FLAGS,
        close_fds=True,
    )
    log("Opened Python desktop window.")
    return None


def acquire_mutex():
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    wait = kernel32.WaitForSingleObject(handle, 180000)
    if wait not in (0, 0x80):
        kernel32.CloseHandle(handle)
        return None
    return handle


def release_mutex(handle) -> None:
    if not handle:
        return
    ctypes.windll.kernel32.ReleaseMutex(handle)
    ctypes.windll.kernel32.CloseHandle(handle)


def main() -> int:
    log("Launcher started.")
    handle = acquire_mutex()
    if handle is None:
        show_error("Another launcher is still starting the services. Please wait, then try again.")
        return 1
    try:
        # The native window reads the user's processing options and starts its
        # own services. Only the legacy Python window needs them started here.
        if not (TAURI_EXE.is_file() or TAURI_BUILD_EXE.is_file()):
            for step in (ensure_ollama, ensure_speech, ensure_api):
                problem = step()
                if problem:
                    show_error(problem)
                    return 1
        problem = open_desktop()
        if problem:
            show_error(problem)
            return 1
        log("Launcher finished.")
        return 0
    except Exception as exc:
        show_error("The launcher failed:\n" + str(exc))
        return 1
    finally:
        release_mutex(handle)


if __name__ == "__main__":
    sys.exit(main())
