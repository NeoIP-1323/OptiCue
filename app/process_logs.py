"""Shared desktop diagnostics, also runnable with just the Python standard library.

Each reader joins the desktop's Windows job before it starts a service. It
receives output by pipe, so the service never locks a log file during rotation.
"""
from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from tempfile import NamedTemporaryFile
from pathlib import Path
from typing import BinaryIO

MAX_BYTES = 5 * 1024 * 1024
MAX_LINE = 64 * 1024
SERVICE_JOB = r"Local\OptiCue.Services.v1"  # Same name as services.rs.
NORMAL_DAYS = 7
ERROR_DAYS = 30
MANAGED = ("api.log", "speech.log", "ollama.log", "launcher.log", "desktop.crash.log")
_STAMP = re.compile(rb"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ")
_ERROR = re.compile(
    rb"(?i)\b(?:\w*error[s]?|\w*exception|fatal|critical|panic|traceback|failed|failure|"
    rb"unavailable|timed out|timeout|could not|couldn.t|did not start|crash(?:ed)?|"
    rb"out of memory|access denied|refused|aborted|unhandled|not found)\b"
    rb'|HTTP/\d(?:\.\d)?"?\s+[45]\d\d\b|\|\s*[45]\d\d\s*\|'
)

# Drop the whole record, including quoted, whitespace-separated or nested values.
# Ollama's startup line can include a complete dump of its environment.
_PRIVATE = re.compile(
    r"(?i)(?:\benv(?:ironment)?['\"]?\s*[:=]|\benviron\(|\.env\b|"
    r"authorization|bearer\s+|api[-_ ]?key|password|passwd|secret|"
    r"token['\"]?\s*[:=]|[?&]key=|\b(?:sk-|hf_)[\w-]{8,}|://[^/:\s]+:[^/\s]+@)"
)
_ENV_ASSIGNMENT = re.compile(r"(?:^|[\r\n])[ \t]*(?:export\s+|set\s+)?[A-Z][A-Z0-9_]*\s*=")

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.CreateMutexW.restype = wintypes.HANDLE
    _kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.ReleaseMutex.argtypes = _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD)
    _kernel.OpenJobObjectW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.OpenJobObjectW.restype = wintypes.HANDLE
    _kernel.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", _BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
            ("memory_limits_and_peaks", ctypes.c_size_t * 4),
        ]


@contextmanager
def service_lease(name: str):
    """Keep shared services alive while this legacy Python desktop is open."""
    job = _kernel.CreateJobObjectW(None, name)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        yield
    finally:
        _kernel.CloseHandle(job)


def _join_service_job(name: str) -> None:
    # Open only. If the last window exited before this reader started, no
    # worker may be spawned. Never let a child keep the job's last handle.
    job = _kernel.OpenJobObjectW(1, False, name)  # JOB_OBJECT_ASSIGN_PROCESS
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not _kernel.AssignProcessToJobObject(job, _kernel.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _kernel.CloseHandle(job)


@contextmanager
def _exclusive(path: Path):
    """Share a short, per-file lock with the native Windows launcher."""
    if os.name != "nt":
        yield
        return
    name = "Local\\ITP4258_Subtitle_Log_" + path.name
    handle = _kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if _kernel.WaitForSingleObject(handle, 1000) not in (0, 0x80):
            raise OSError("The log is busy")
        try:
            yield
        finally:
            _kernel.ReleaseMutex(handle)
    finally:
        _kernel.CloseHandle(handle)


def _retained(records: bytes, now: datetime, modified: datetime, crash: bool) -> bytes:
    """Expire individual records even in continuously written or mixed log files."""
    normal = (now - timedelta(days=NORMAL_DAYS)).strftime("%Y-%m-%d %H:%M:%S").encode()
    errors = (now - timedelta(days=ERROR_DAYS)).strftime("%Y-%m-%d %H:%M:%S").encode()
    legacy = modified.strftime("%Y-%m-%d %H:%M:%S").encode()
    kept = bytearray()
    previous_error = crash
    stamp = legacy
    tracing = False
    for line in records.splitlines(keepends=True):
        match = _STAMP.match(line)
        if match:
            stamp = match[1]
            body = line[match.end():]
            # Service output gives every line of a Python traceback its own timestamp.
            continuation = tracing and (body.startswith((b" ", b"\t", b"During handling", b"The above")) or not body.strip())
            tracing = continuation or b"Traceback (most recent call last)" in body
            previous_error = crash or tracing or bool(_ERROR.search(body))
        elif stamp == legacy:
            # A pre-timestamp file or trace may be a single multi-line record.
            previous_error = crash or previous_error or bool(_ERROR.search(line))
        if stamp > (errors if previous_error else normal):
            kept.extend(line)
    return bytes(kept)


def prune_logs(folder: Path, now: datetime | None = None) -> None:
    """Best effort. Only the known service logs and their three generations are eligible."""
    now = now or datetime.now()
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        return
    for name in MANAGED:
        active = folder / name
        try:
            with _exclusive(active):
                for suffix in ("", ".1", ".2", ".3"):
                    path = folder / (name + suffix)
                    try:
                        if not path.is_file() or path.is_symlink():
                            continue
                        before = path.stat()
                        if before.st_nlink != 1 or before.st_size > max(MAX_BYTES, 5 * 1024 * 1024) + MAX_LINE * 4:
                            continue
                        raw = path.read_bytes()
                        retained = _retained(raw, now, datetime.fromtimestamp(before.st_mtime),
                                             name == "desktop.crash.log")
                        if retained == raw or path.stat().st_mtime_ns != before.st_mtime_ns:
                            continue
                        if not retained:
                            path.unlink()
                            continue
                        # Never truncate in place. Leave the original intact on a lock or disk error.
                        with NamedTemporaryFile(dir=folder, prefix=".retention-", delete=False) as out:
                            tmp = Path(out.name)
                            try:
                                out.write(retained)
                                out.flush()
                            except OSError:
                                out.close()
                                tmp.unlink(missing_ok=True)
                                raise
                        try:
                            os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
                            tmp.replace(path)
                        finally:
                            tmp.unlink(missing_ok=True)
                    except (OSError, ValueError, OverflowError):
                        continue
        except OSError:
            continue


def _daily_cleanup(folder: Path) -> None:
    import time
    while True:
        try:
            prune_logs(folder)
        except OSError:
            pass
        time.sleep(24 * 60 * 60)


def _prepare(path: Path, incoming: int) -> None:
    """Roll before the next write. Move the active file first to detect locks
    before touching any history. Recover an interrupted rotation on next use.
    """
    try:
        if path.stat().st_size + incoming <= MAX_BYTES:
            return
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_name(path.name + ".rotating")
        if not pending.exists():
            return
    else:
        pending = path.with_name(path.name + ".rotating")
        path.replace(pending)
    for n in (2, 1):
        previous = path.with_name(f"{path.name}.{n}")
        if previous.exists():
            previous.replace(path.with_name(f"{path.name}.{n + 1}"))
    pending.replace(path.with_name(path.name + ".1"))


def append_log(path: Path, message: str) -> bool:
    """Write one UTF-8 record. Diagnostics must not bring down the application."""
    if len(message) > MAX_LINE:
        message = "[oversized log record omitted]"
    elif _PRIVATE.search(message) or _ENV_ASSIGNMENT.search(message):
        message = "[private configuration omitted]"
    message = message.rstrip("\r\n").replace("\r", " ").replace("\n", " | ")
    line = datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " " + message + "\n"
    data = line.encode("utf-8", errors="replace")
    try:
        with _exclusive(path):
            _prepare(path, len(data))
            with path.open("ab") as out:
                out.write(data)
        return True
    except OSError:
        return False


def open_crash_log(path: Path) -> BinaryIO:
    """faulthandler needs a stable file descriptor until the process exits."""
    with _exclusive(path):
        _prepare(path, 1)
        return path.open("ab")


def consume(stream: BinaryIO, path: Path) -> None:
    # Bound memory even when a server emits megabytes without a newline.
    # Keep draining on disk errors so the service's next print cannot block.
    missed = 0
    while raw := stream.readline(MAX_LINE + 1):
        if len(raw) > MAX_LINE:
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(MAX_LINE + 1)
            message = "[oversized log record omitted]"
        else:
            message = raw.decode("utf-8", errors="replace")
        if missed and append_log(path, f"Log unavailable earlier. Skipped {missed} record(s)."):
            missed = 0
        if not append_log(path, message):
            missed += 1


def _read_output(stream: BinaryIO, path: Path) -> None:
    # One maintenance thread per local API, independent of the UI and model processes.
    if path.name == "api.log" and path.parent.name == "logs":
        import threading
        threading.Thread(target=_daily_cleanup, args=(path.parent,), daemon=True).start()
    consume(stream, path)


def _run_service(path: Path, name: str, command: list[str]) -> int:
    import subprocess

    try:
        _join_service_job(name)
        child = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
    except OSError as exc:
        append_log(path, f"Managed service startup failed (Windows error {exc.winerror}).")
        return 1
    with child.stdout:
        _read_output(child.stdout, path)
    return child.wait()


if __name__ == "__main__":
    if len(sys.argv) == 2:
        # Older launchers send output directly to stdin.
        _read_output(sys.stdin.buffer, Path(sys.argv[1]))
    else:
        raise SystemExit(_run_service(Path(sys.argv[1]), sys.argv[2], sys.argv[3:]))
