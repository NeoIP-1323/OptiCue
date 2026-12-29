"""Windows desktop fallback for OptiCue.

This is a PC application. It talks to the local service on 127.0.0.1:8000.
It does not open a browser.
"""
from __future__ import annotations

import ctypes
import faulthandler
import json
import mimetypes
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk
from urllib import error, request

from app import process_logs

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:
    DND_FILES = None
    TkinterDnD = None

API = "http://127.0.0.1:8000"
ALLOWED_EXT = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts",
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
}
VIDEO_TYPES = [
    ("Video and audio", "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.mpg *.mpeg *.ts *.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus"),
]
STAGE_LABELS = {
    "uploaded": "Uploaded",
    "extracting": "Extracting audio",
    "transcribing": "Transcribing",
    "researching": "Researching",
    "translating": "Translating",
    "double-checking": "Double-checking",
    "done": "Done",
    "failed": "Failed",
}


def api_json(path: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None, timeout: float = 120):
    req = request.Request(API + path, data=data, headers=headers or {}, method=method)
    try:
        with request.urlopen(req, timeout=timeout) as res:
            body = res.read()
            return res.status, json.loads(body.decode("utf-8")) if body else {}
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = {"detail": body}
        return exc.code, payload


def api_text(path: str) -> str:
    with request.urlopen(API + path, timeout=120) as res:
        return res.read().decode("utf-8")


# Matches the service default MAX_UPLOAD_MB. Used only when the app cannot send local_path.
MAX_UPLOAD_MB = 2048


def _api_is_localhost() -> bool:
    return "127.0.0.1" in API or "localhost" in API


def _content_disposition_file(file_field: str, filename: str) -> bytes:
    """Build a Content-Disposition line safe for brackets, apostrophes, and non-ASCII names."""
    from urllib.parse import quote

    banned = set('"\\\r\n')
    ascii_name = []
    for ch in filename:
        if ch.isascii() and ch not in banned:
            ascii_name.append(ch)
        else:
            ascii_name.append("_")
    safe = "".join(ascii_name) or "upload"
    encoded = quote(filename, safe="")
    return (
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe}"; '
        f"filename*=UTF-8''{encoded}\r\n"
    ).encode("utf-8")


def multipart_fields(fields: dict[str, str]) -> tuple[bytes, str]:
    """Build a multipart body with form fields only (no file bytes)."""
    boundary = "----SubtitleApp" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), boundary


def multipart(fields: dict[str, str], file_field: str, file_path: Path) -> tuple[bytes, str]:
    """Build a multipart body that streams the file in chunks. Never loads the whole file at once."""
    boundary = "----SubtitleApp" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(value.encode("utf-8"))
        chunks.append(b"\r\n")
    filename = file_path.name
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    chunks.append(f"--{boundary}\r\n".encode())
    chunks.append(_content_disposition_file(file_field, filename))
    chunks.append(f"Content-Type: {mime}\r\n\r\n".encode())
    with file_path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            chunks.append(block)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), boundary


# Closing the last OptiCue window also stops the services the app needs:
# the subtitle API on 8000, the Cohere speech server on 8101, and the Ollama
# background server on 11434. While another app window is still open, they keep running.
APP_TITLE = "OptiCue"
LAUNCHER_MUTEX = "Local\\ITP4258_OptiCue_Launcher"
LOG_DIR = Path(__file__).resolve().parent / "logs"
CREATE_NO_WINDOW = 0x08000000
REQUIRED_SERVICES = (
    # port, label, words that must all be in the command line, words that must not be in it
    (8000, "subtitle service", ("uvicorn", "app.main:app"), ()),
    (8101, "Cohere speech server", ("speech_server.cohere_server",), ()),
    (11434, "Ollama background server", ("ollama.exe", "serve"), ("ollama app.exe",)),
)


def _close_log(message: str) -> None:
    process_logs.append_log(LOG_DIR / "launcher.log", message)


def _run_hidden(args: list[str]) -> str:
    try:
        res = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW, timeout=30,
        )
        return res.stdout or ""
    except Exception:
        return ""


def other_app_windows(own_pid: int) -> list[int]:
    """Process ids of other OptiCue main windows. Dialogs are not counted."""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if title.value != APP_TITLE:
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        is_tk = cls.value == "TkTopLevel"
        is_tauri = ("Tao" in cls.value or "WRY" in cls.value or "Tauri" in cls.value)
        if not (is_tk or is_tauri):
            return True
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value and owner.value != own_pid:
            found.append(int(owner.value))
        return True

    cb = callback_type(visit)
    user32.EnumWindows(cb, 0)
    return found


def _listening_pids() -> dict[int, set[int]]:
    ports = {port for port, _label, _need, _deny in REQUIRED_SERVICES}
    result: dict[int, set[int]] = {port: set() for port in ports}
    for line in _run_hidden(["netstat", "-ano", "-p", "TCP"]).splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        local = parts[1]
        try:
            port = int(local.rsplit(":", 1)[1])
            pid = int(parts[4])
        except (ValueError, IndexError):
            continue
        if port in ports and pid > 0:
            result[port].add(pid)
    return result


def _process_table() -> dict[int, tuple[int, str, str]]:
    """pid -> (parent pid, exe name, command line), from one PowerShell query."""
    text = _run_hidden([
        "powershell", "-NoProfile", "-NonInteractive", "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress",
    ])
    table: dict[int, tuple[int, str, str]] = {}
    try:
        rows = json.loads(text) if text.strip() else []
    except json.JSONDecodeError:
        rows = []
    if isinstance(rows, dict):
        rows = [rows]
    for row in rows:
        try:
            table[int(row["ProcessId"])] = (
                int(row.get("ParentProcessId") or 0),
                str(row.get("Name") or ""),
                str(row.get("CommandLine") or ""),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return table


def _matches(command: str, need: tuple[str, ...], deny: tuple[str, ...]) -> bool:
    low = (command or "").lower()
    return all(word.lower() in low for word in need) and not any(word.lower() in low for word in deny)


def _tree_root(pid: int, table: dict[int, tuple[int, str, str]]) -> int:
    """Walk up through launcher stubs (the venv python.exe starts the real python.exe)."""
    current = pid
    for _ in range(5):
        parent = table.get(current, (0, "", ""))[0]
        if parent and parent in table and table[parent][2] and table[parent][2] == table[current][2]:
            current = parent
            continue
        break
    return current


def stop_required_services() -> list[str]:
    """Stop the API, the Cohere speech server, and the Ollama server, with their child processes."""
    notes: list[str] = []
    requested = []
    listening = _listening_pids()
    table = _process_table()
    for port, label, need, deny in REQUIRED_SERVICES:
        pids = listening.get(port) or set()
        if not pids:
            notes.append(label + " on " + str(port) + " was not running.")
            continue
        for pid in sorted(pids):
            parent, _, command = table.get(pid, (0, "", ""))
            if port == 11434 and table.get(parent, (0, "", ""))[1].lower() == "ollama app.exe":
                notes.append("Ollama is managed by its tray app. Left it running.")
                continue
            if not _matches(command, need, deny):
                notes.append("Port " + str(port) + " is held by another program (pid " + str(pid) + "); left running.")
                continue
            root = _tree_root(pid, table)
            _run_hidden(["taskkill", "/PID", str(root), "/T", "/F"])
            requested.append((port, label, pid))
    deadline = time.monotonic() + 10
    while requested:
        left = _listening_pids()
        remaining = []
        for port, label, pid in requested:
            if pid not in left.get(port, set()):
                notes.append(f"Stopped {label} on {port} (pid {pid}).")
            elif time.monotonic() >= deadline:
                notes.append(f"{label} on {port} (pid {pid}) is still listening.")
            else:
                remaining.append((port, label, pid))
        requested = remaining
        if requested:
            time.sleep(0.3)
    for note in notes:
        _close_log("Close: " + note)
    return notes


def stop_services_if_last_window(own_pid: int) -> bool:
    """Stop the required services only when no other app window is open.

    Waits for the launcher mutex first, so a launcher that is starting services
    and opening a new window finishes before this checks for other windows.
    """
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, LAUNCHER_MUTEX)
    held = False
    if handle:
        held = kernel32.WaitForSingleObject(handle, 180000) in (0, 0x80)
    try:
        others = other_app_windows(own_pid)
        if others:
            _close_log("Close: another OptiCue window is open (pid " + ", ".join(map(str, others)) + "); services kept running.")
            return False
        _close_log("Close: last OptiCue window closed; stopping required services.")
        stop_required_services()
        return True
    finally:
        if handle:
            if held:
                kernel32.ReleaseMutex(handle)
            kernel32.CloseHandle(handle)


def _parse_drop_paths(raw: str) -> list[str]:
    """Parse a tkdnd DND_FILES string into file paths without Tcl backslash mangling."""
    text = (raw or "").strip()
    if not text:
        return []
    if os.path.exists(text):
        return [text]
    paths: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if text[i] == "{":
            depth = 1
            start = i + 1
            i += 1
            while i < n and depth > 0:
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                i += 1
            item = text[start : i - 1] if depth == 0 else text[start:]
            if item:
                paths.append(item)
        else:
            start = i
            while i < n and not text[i].isspace():
                i += 1
            item = text[start:i]
            if item:
                paths.append(item)
    return paths


_AppBases = (tk.Tk, TkinterDnD.DnDWrapper) if TkinterDnD is not None else (tk.Tk,)


class SubtitleApp(*_AppBases):
    def __init__(self):
        tk.Tk.__init__(self)
        self.title(APP_TITLE)
        self.geometry("760x720")
        self.minsize(640, 600)
        self.configure(bg="#f4f6f8")
        self.video: Path | None = None
        self._job_video: Path | None = None
        self.job_id: str | None = None
        self._starting = False
        self.polling = False
        self.languages: list[dict] = []
        self.spoken_codes: dict[str, str] = {}
        self.target_codes: dict[str, str] = {}
        self._closing = False
        self._poll_failures = 0
        self.languages_loaded = False
        self._drop_enabled = False
        self._build()
        self.start_btn.configure(state="disabled")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._enable_drop()
        self.after(100, self._load_languages)

    def _on_close(self):
        if self._closing:
            return
        self._closing = True
        self.polling = False
        try:
            self.status.configure(text="Closing")
            self.update_idletasks()
        except Exception:
            pass
        try:
            stop_services_if_last_window(os.getpid())
        except Exception as exc:
            _close_log("Close: could not stop services: " + str(exc))
        self.destroy()

    def _build(self):
        pad = {"padx": 18, "pady": 6}
        title = tk.Label(self, text=APP_TITLE, font=("Segoe UI", 20, "bold"), bg="#f4f6f8", fg="#1d1f23")
        title.pack(anchor="w", padx=22, pady=(18, 0))
        tk.Label(
            self,
            text="Choose a video, choose the languages, and press Start.",
            font=("Segoe UI", 10),
            bg="#f4f6f8",
            fg="#555555",
        ).pack(anchor="w", padx=22, pady=(0, 8))

        card = tk.Frame(self, bg="white", highlightbackground="#e1e4ea", highlightthickness=1)
        card.pack(fill="x", padx=22, pady=8)

        self.drop = tk.Label(
            card,
            text="Drop a video here, or click to choose one\nMP4, MKV, MOV, and other common video or audio files",
            font=("Segoe UI", 11),
            bg="#f8fafc",
            fg="#1d1f23",
            relief="groove",
            bd=1,
            height=5,
            wraplength=660,
            justify="center",
            cursor="hand2",
        )
        self.drop.pack(fill="x", padx=16, pady=16)
        self.drop.bind("<Button-1>", lambda _e: self.choose_file())

        row = tk.Frame(card, bg="white")
        row.pack(fill="x", padx=16)
        left = tk.Frame(row, bg="white")
        right = tk.Frame(row, bg="white")
        left.pack(side="left", fill="x", expand=True, padx=(0, 8))
        right.pack(side="left", fill="x", expand=True, padx=(8, 0))
        tk.Label(left, text="Spoken language", font=("Segoe UI", 10, "bold"), bg="white").pack(anchor="w")
        self.spoken = ttk.Combobox(left, state="readonly", font=("Segoe UI", 10))
        self.spoken.pack(fill="x", pady=(4, 8))
        tk.Label(right, text="Translate to", font=("Segoe UI", 10, "bold"), bg="white").pack(anchor="w")
        self.target = ttk.Combobox(right, state="readonly", font=("Segoe UI", 10))
        self.target.pack(fill="x", pady=(4, 8))

        tk.Label(card, text="Title (optional, used for background research)", font=("Segoe UI", 10, "bold"), bg="white").pack(anchor="w", padx=16)
        self.title_var = tk.StringVar()
        title_box = tk.Frame(card, bg="#8b95a5", padx=1, pady=1)
        title_box.pack(fill="x", padx=16, pady=(4, 10))
        self.title_entry = tk.Entry(title_box, textvariable=self.title_var, font=("Segoe UI", 10), relief="flat", bd=0, bg="white")
        self.title_entry.pack(fill="x", ipady=6)
        self.title_entry.insert(0, "Leave blank to use the file name")
        self.title_entry.configure(fg="#777777")
        def _clear_placeholder(_event=None):
            if self.title_entry.get() == "Leave blank to use the file name":
                self.title_entry.delete(0, "end")
                self.title_entry.configure(fg="#1d1f23")
        def _restore_placeholder(_event=None):
            if not self.title_entry.get().strip():
                self.title_entry.delete(0, "end")
                self.title_entry.insert(0, "Leave blank to use the file name")
                self.title_entry.configure(fg="#777777")
        self.title_entry.bind("<FocusIn>", _clear_placeholder)
        self.title_entry.bind("<FocusOut>", _restore_placeholder)

        self.start_btn = tk.Button(
            card,
            text="Start",
            font=("Segoe UI", 11, "bold"),
            bg="#2457d6",
            fg="white",
            activebackground="#1d46b0",
            activeforeground="white",
            relief="flat",
            padx=18,
            pady=6,
            command=self.start,
        )
        self.start_btn.pack(anchor="w", padx=16, pady=(0, 16))

        progress_card = tk.Frame(self, bg="white", highlightbackground="#e1e4ea", highlightthickness=1)
        progress_card.pack(fill="both", expand=True, padx=22, pady=(8, 18))
        tk.Label(progress_card, text="Progress", font=("Segoe UI", 12, "bold"), bg="white").pack(anchor="w", padx=16, pady=(12, 6))
        self.bar = ttk.Progressbar(progress_card, maximum=100)
        self.bar.pack(fill="x", padx=16)
        self.status = tk.Label(progress_card, text="Waiting", font=("Segoe UI", 10), bg="white", anchor="w")
        self.status.pack(fill="x", padx=16, pady=(6, 2))
        self.stage_line = tk.Label(progress_card, text="", font=("Segoe UI", 9), bg="white", fg="#555555", anchor="w")
        self.stage_line.pack(fill="x", padx=16)

        buttons = tk.Frame(progress_card, bg="white")
        buttons.pack(fill="x", padx=16, pady=(8, 4))
        self.save_translated = tk.Button(buttons, text="Save translated subtitle", command=lambda: self.save_subtitle("translated"), state="disabled")
        self.save_original = tk.Button(buttons, text="Save original-language subtitle", command=lambda: self.save_subtitle("original"), state="disabled")
        self.save_translated.pack(side="left", padx=(0, 8))
        self.save_original.pack(side="left")

        self.preview = tk.Text(progress_card, height=12, font=("Consolas", 10), wrap="word", state="disabled")
        self.preview.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        self.downloads: dict = {}

    def _enable_drop(self):
        """Enable native OLE drag-and-drop via tkinterdnd2, or fall back to click-to-choose."""
        if TkinterDnD is None or DND_FILES is None:
            self._set_choose_only_label()
            return
        try:
            self.TkdndVersion = TkinterDnD.require(self)
            self.drop_target_register(DND_FILES)
            self.dnd_bind("<<Drop>>", self._on_drop)
            self.drop.drop_target_register(DND_FILES)
            self.drop.dnd_bind("<<Drop>>", self._on_drop)
            self._drop_enabled = True
        except Exception as exc:
            _close_log("Drop: tkinterdnd2 unavailable, falling back to Choose file only: " + str(exc))
            self._set_choose_only_label()

    def _set_choose_only_label(self):
        if self.video is None:
            self.drop.configure(
                text="Click to choose a video\nMP4, MKV, MOV, and other common video or audio files"
            )

    def _is_busy(self) -> bool:
        return self._starting or self.polling

    def _clear_finished_result(self):
        self.job_id = None
        self._job_video = None
        self.downloads = {}
        self.save_translated.configure(state="disabled")
        self.save_original.configure(state="disabled")
        self._set_preview("")
        self.bar["value"] = 0
        self.stage_line.configure(text="")
        if self.languages_loaded:
            self.status.configure(text="Ready")

    def _on_drop(self, event):
        paths = _parse_drop_paths(getattr(event, "data", ""))
        if paths:
            self.after(0, lambda ps=paths: self._handle_drop_paths(ps))
        return getattr(event, "action", "copy")

    def _handle_drop_paths(self, paths: list[str]):
        if self._is_busy():
            messagebox.showinfo(
                APP_TITLE,
                "A job is currently running. Wait for it to finish before choosing another video.",
            )
            return
        if not paths:
            return
        chosen = Path(paths[0])
        ok = self.set_video(chosen)
        if len(paths) > 1:
            ignored = len(paths) - 1
            if ok:
                self.status.configure(
                    text=f"Selected {chosen.name} ({ignored} other dropped file(s) ignored)"
                )
                messagebox.showinfo(
                    APP_TITLE,
                    f"Only one file can be processed at a time.\n"
                    f"Using: {chosen.name}\n"
                    f"Ignored {ignored} other dropped file(s).",
                )

    def choose_file(self):
        if self._is_busy():
            messagebox.showinfo(
                APP_TITLE,
                "A job is currently running. Wait for it to finish before choosing another video.",
            )
            return
        path = filedialog.askopenfilename(title="Choose a video", filetypes=VIDEO_TYPES)
        if path:
            self.set_video(Path(path))

    def set_video(self, path: Path) -> bool:
        if self._is_busy():
            messagebox.showinfo(
                APP_TITLE,
                "A job is currently running. Wait for it to finish before choosing another video.",
            )
            return False
        if not path.is_file():
            messagebox.showerror(APP_TITLE, "That file could not be opened.")
            return False
        ext = path.suffix.lower()
        if ext not in ALLOWED_EXT:
            messagebox.showerror(
                APP_TITLE,
                f"Unsupported file type: {ext or '(none)'}\nChoose a supported video or audio file.",
            )
            return False
        if self.downloads or self.job_id or self._job_video is not None or self.bar["value"] > 0:
            self._clear_finished_result()
        self.video = path
        size = path.stat().st_size / (1024 * 1024)
        self.drop.configure(text=f"{path.name}\n{size:.1f} MB")
        return True

    def _load_languages(self):
        # Runs off the UI thread, and keeps trying, so the window does not freeze
        # while the service is starting and the lists fill in once it answers.
        threading.Thread(target=self._fetch_languages, daemon=True).start()

    def _fetch_languages(self):
        try:
            status, data = api_json("/api/v1/languages", timeout=5)
            if status != 200:
                raise RuntimeError(data)
            languages = data.get("languages") or []
            if not languages:
                raise RuntimeError("no languages")
        except Exception:
            if not self._closing:
                self.after(0, lambda: self.status.configure(text="The subtitle service is not running. Waiting for it."))
                self.after(2000, self._load_languages)
            return
        self.after(0, lambda: self._apply_languages(languages))

    def _apply_languages(self, languages: list[dict]):
        self.languages = languages
        spoken_names = ["Auto detect"]
        self.spoken_codes = {"Auto detect": "auto"}
        target_names = []
        self.target_codes = {}
        for item in self.languages:
            code = item["code"]
            name = item["name"]
            target_names.append(name)
            self.target_codes[name] = code
            if code != "none":
                spoken_names.append(name)
                self.spoken_codes[name] = code
        self.spoken["values"] = spoken_names
        self.spoken.set("Auto detect")
        self.target["values"] = target_names
        if target_names:
            self.target.set("Traditional Chinese" if "Traditional Chinese" in target_names else target_names[0])
        self.languages_loaded = True
        if not self._is_busy():
            self.start_btn.configure(state="normal")
        if self.status.cget("text").startswith("The subtitle service is not running"):
            self.status.configure(text="Waiting")

    def start(self):
        if self.video is None:
            messagebox.showinfo(APP_TITLE, "Choose a video first.")
            return
        if self._is_busy():
            return
        if not self.languages_loaded:
            messagebox.showinfo(APP_TITLE, "The language list is not loaded yet. Wait until the subtitle service answers.")
            return
        ext = self.video.suffix.lower()
        if ext not in ALLOWED_EXT:
            messagebox.showerror(
                APP_TITLE,
                f"Unsupported file type: {ext or '(none)'}\nChoose a supported video or audio file.",
            )
            return
        # Local desktop + local API: send the path so ffmpeg can extract audio.
        # Only when that path cannot be used, a whole-file upload would be needed.
        if not _api_is_localhost():
            try:
                size = self.video.stat().st_size
            except OSError as exc:
                messagebox.showerror(APP_TITLE, str(exc))
                return
            limit = MAX_UPLOAD_MB * 1024 * 1024
            if size > limit:
                messagebox.showerror(
                    APP_TITLE,
                    f"This file is about {size // (1024 * 1024)} MB, which is over the "
                    f"{MAX_UPLOAD_MB} MB upload limit. Point the app at a local subtitle "
                    "service so it can use the file path and extract audio with ffmpeg "
                    "instead of uploading the whole video.",
                )
                return
        self._starting = True
        self._job_video = self.video
        self.job_id = None
        self.downloads = {}
        self.start_btn.configure(state="disabled")
        self.drop.configure(cursor="arrow")
        self.save_translated.configure(state="disabled")
        self.save_original.configure(state="disabled")
        self._set_preview("")
        self.bar["value"] = 0
        self.status.configure(text="Starting" if _api_is_localhost() else "Uploading")
        self.stage_line.configure(text="")
        video = self.video
        fields = {
            "title": "" if self.title_var.get().strip() == "Leave blank to use the file name" else self.title_var.get().strip(),
            "target_language": self.target_codes.get(self.target.get(), "none"),
            "spoken_language": self.spoken_codes.get(self.spoken.get(), "auto"),
        }
        threading.Thread(target=self._upload, args=(video, fields), daemon=True).start()

    def _upload(self, video: Path, fields: dict[str, str]):
        try:
            # Preferred for this PC app: send the local path. The API keeps it and
            # the pipeline runs ffmpeg for audio only. No whole-video upload.
            if _api_is_localhost():
                fields["local_path"] = str(video.resolve())
                body, boundary = multipart_fields(fields)
            else:
                body, boundary = multipart(fields, "file", video)
            status, data = api_json(
                "/api/v1/jobs",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            if status not in (200, 202):
                detail = data.get("detail") if isinstance(data, dict) else data
                raise RuntimeError(detail or ("Could not start job" if _api_is_localhost() else "Upload failed"))
            job_id = data["job_id"]
            self.after(0, lambda jid=job_id: self._begin_polling(jid))
        except Exception as exc:
            self.after(0, lambda msg=str(exc): self._fail(msg))

    def _begin_polling(self, job_id: str):
        if self._closing:
            return
        self.job_id = job_id
        self._starting = False
        self.polling = True
        self._poll_failures = 0
        self._poll()

    def _poll(self):
        if not self.job_id or not self.polling or self._closing:
            return
        threading.Thread(target=self._poll_once, args=(self.job_id,), daemon=True).start()

    def _poll_once(self, job_id: str):
        try:
            status, job = api_json(f"/api/v1/jobs/{job_id}", timeout=15)
            if status == 404:
                detail = job.get("detail") if isinstance(job, dict) else "Job not found"
                self.after(0, lambda msg=detail: self._fail(msg))
                return
            if status != 200:
                raise RuntimeError(job.get("detail") if isinstance(job, dict) else "Could not read progress")
            self.after(0, lambda j=job: self._show_job(j))
        except Exception as exc:
            self.after(0, lambda msg=str(exc): self._poll_failed(msg))

    def _poll_failed(self, message: str):
        # A transient failure to read progress does not mean the job stopped.
        # Keep following the job and keep Start disabled so a duplicate job cannot be queued.
        if self._closing or not self.polling:
            return
        self._poll_failures += 1
        delay = 2000 if self._poll_failures <= 10 else 5000
        self.status.configure(
            text=f"Could not reach the subtitle service (attempt {self._poll_failures}). Still waiting for the running job..."
        )
        self.after(delay, self._poll)

    def _stage_display(self, stage_name: str, fallback: str = "") -> str:
        if stage_name == "uploaded" and _api_is_localhost():
            return "Selected"
        return STAGE_LABELS.get(stage_name, fallback or stage_name)

    def _show_job(self, job: dict):
        if self._closing or job.get("job_id") != self.job_id:
            return
        self._poll_failures = 0
        pct = max(0.0, min(100.0, float(job.get("percent") or 0)))
        self.bar["value"] = pct
        raw_stage = job.get("stage") or ""
        if job.get("status") == "queued":
            stage = "Waiting for the current job to finish"
        elif raw_stage == "uploaded" and _api_is_localhost():
            stage = "Starting"
        else:
            stage = job.get("stage_label") or self._stage_display(raw_stage)
        spoken = job.get("spoken_language")
        extra = f" · Spoken language: {spoken}" if spoken else ""
        self.status.configure(text=f"{pct:.0f}% · {stage}{extra}")
        planned = ["uploaded", *(job.get("planned_stages") or []), "done"]
        current = job.get("failed_stage") if job.get("status") == "failed" else raw_stage
        labels = []
        for name in planned:
            label = self._stage_display(name)
            if name == current and job.get("status") != "done":
                label = "[" + label + "]"
            labels.append(label)
        self.stage_line.configure(text="  →  ".join(labels))
        if job.get("status") == "failed":
            self._starting = False
            self.polling = False
            self.start_btn.configure(state="normal")
            self.drop.configure(cursor="hand2")
            self.status.configure(text="Failed: " + (job.get("error") or "unknown error"))
            return
        if job.get("status") == "done":
            self._starting = False
            self.polling = False
            self.start_btn.configure(state="normal")
            self.drop.configure(cursor="hand2")
            self.downloads = job.get("downloads") or {}
            if self.downloads.get("translated_srt"):
                self.save_translated.configure(state="normal")
            if self.downloads.get("original_srt"):
                self.save_original.configure(state="normal")
            threading.Thread(target=self._load_preview, args=(self.job_id,), daemon=True).start()
            return
        self.after(1000, self._poll)

    def _load_preview(self, job_id: str | None):
        path = self.downloads.get("translated_srt") or self.downloads.get("original_srt")
        if not path:
            return
        try:
            text = api_text(path)
        except Exception as exc:
            text = str(exc)
        self.after(0, lambda t=text, jid=job_id: self._apply_preview(jid, t))

    def _apply_preview(self, job_id: str | None, text: str):
        if self._closing or job_id != self.job_id:
            return
        self._set_preview(text)

    def _set_preview(self, text: str):
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", text)
        self.preview.configure(state="disabled")

    def save_subtitle(self, version: str):
        key = "translated_srt" if version == "translated" else "original_srt"
        path = self.downloads.get(key)
        if not path:
            return
        source_video = self._job_video or self.video
        dest = filedialog.asksaveasfilename(
            title="Save subtitle",
            defaultextension=".srt",
            filetypes=[("SubRip subtitle", "*.srt")],
            initialfile=f"{source_video.stem if source_video else 'subtitle'}_{version}.srt",
        )
        if not dest:
            return
        try:
            Path(dest).write_text(api_text(path), encoding="utf-8")
        except Exception as exc:
            messagebox.showerror(APP_TITLE, str(exc))

    def _fail(self, message: str):
        self._starting = False
        self.polling = False
        self.start_btn.configure(state="normal" if self.languages_loaded else "disabled")
        self.drop.configure(cursor="hand2")
        self.status.configure(text=message)


def _enable_crash_log():
    try:
        log_file = process_logs.open_crash_log(LOG_DIR / "desktop.crash.log")
        faulthandler.enable(file=log_file, all_threads=True)
        return log_file
    except Exception:
        return None


if __name__ == "__main__":
    _crash_fh = _enable_crash_log()
    SubtitleApp().mainloop()
