"""Prepare the two shared model caches without touching running inference jobs."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
from queue import Empty, Queue
import socket
import subprocess
import sys
import threading
import time

SPEECH = "CohereLabs/cohere-transcribe-2.0"
LLM = "gemma4:12b"
OLLAMA_URL = "https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-windows-amd64.zip"
OLLAMA_SHA256 = "29af00634c3e9122d0c48bc4973b96b5a1fd62ce359b0a25043c36c522bfc891"


def _progress(percent, detail):
    # Only our messages cross the pipe. Library output can include local paths or signed URLs.
    print(json.dumps([percent, detail]), flush=True)


def _speech():
    from huggingface_hub import snapshot_download
    from safetensors import safe_open
    from tqdm.auto import tqdm

    class BytesWritten(tqdm):
        def display(self, *args, **kwargs):
            if self.unit == "B" and self.desc.startswith("Reconstruct") and self.total:
                # The total grows as the Hub discovers files. Advance on the weights.
                percent = 59 + (int(10 * self.n / self.total) if self.total > 1_000_000_000 else 0)
                _progress(min(69, percent), f"Cohere Transcribe: {self.n / 1e9:.2f} GB saved")
            return True

    options = dict(allow_patterns=["*.model", "*.json", "*.safetensors", "*.txt", "*.jinja", "*.tiktoken"],
                   ignore_patterns=["tests/*"], token=False, tqdm_class=BytesWritten)
    try:
        folder = Path(snapshot_download(SPEECH, local_files_only=True, **options))
        if not (folder / "model.safetensors").is_file():
            raise FileNotFoundError
    except OSError:
        _progress(59, "Downloading Cohere Transcribe from Hugging Face")
        folder = Path(snapshot_download(SPEECH, **options))
    _progress(70, "Checking the speech model, tokenizer and word timing tools")
    from transformers import AutoConfig, AutoModelForSpeechSeq2Seq, AutoProcessor
    from torchaudio.functional import forced_align, merge_tokens

    config = AutoConfig.from_pretrained(folder, local_files_only=True)
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True)
    if (type(config) not in AutoModelForSpeechSeq2Seq._model_mapping
            or not all(callable(f) for f in (processor.align_word_timestamps, forced_align, merge_tokens))):
        raise RuntimeError("Incompatible speech libraries")
    # Reading the header checks the weight file without copying the model into RAM.
    with safe_open(folder / "model.safetensors", framework="pt", device="cpu") as weights:
        if not weights.keys():
            raise ValueError("No speech model weights")
    _progress(71, "Cohere Transcribe is ready")


def _pull(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        connection.request("POST", "/api/pull", json.dumps({"model": LLM, "stream": True}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("Model registry request failed")
        progress, last = 77, 0
        for line in response:
            event = json.loads(line)
            if "error" in event:
                raise RuntimeError("Model pull failed")
            if event.get("status") == "success":
                return
            if event.get("status") == "verifying sha256 digest":
                progress = 93
                _progress(progress, "Verifying the downloaded model")
                continue
            total = int(event.get("total") or 0)
            if total and time.monotonic() - last > 0.4:
                done = int(event.get("completed") or 0)
                if total > 1_000_000_000:
                    progress = max(progress, min(92, 77 + int(15 * done / total)))
                _progress(progress, f"{LLM} layer: {done / 1e6:.0f} of {total / 1e6:.0f} MB")
                last = time.monotonic()
        raise RuntimeError("Incomplete model pull")
    finally:
        connection.close()


def _stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def _worker(python, task, label, report, cancelled):
    """Run the blocking transfer outside setup so Cancel also works during a network stall."""
    cancelled()
    env = dict(os.environ, HF_HUB_DISABLE_IMPLICIT_TOKEN="1", HF_HUB_DISABLE_TELEMETRY="1")
    child = subprocess.Popen([str(python), "-I", "-B", "-u", str(Path(__file__).resolve()), task],
                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    events = Queue()

    def read_events():
        for line in child.stdout:
            try:
                value = json.loads(line)
            except (UnicodeError, ValueError):
                continue
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], int):
                events.put(value)

    reader = threading.Thread(target=read_events, daemon=True)
    reader.start()
    try:
        while reader.is_alive() or not events.empty() or child.poll() is None:
            cancelled()
            try:
                percent, detail = events.get(timeout=0.2)
            except Empty:
                continue
            report(percent, label, detail)
        if child.returncode:
            model = "Cohere Transcribe from Hugging Face" if task == "speech" else f"{LLM} through Ollama"
            raise RuntimeError(f"Could not prepare {model}. Check your connection and available disk space, then retry.")
    finally:
        _stop(child)
        reader.join()
        child.stdout.close()


def _ollama_exe(root, report, cancelled):
    # A cancellation may have left the executable but not its supporting libraries.
    # The verified archive is kept until every member has been extracted.
    archive = root / ".runtime" / "ollama.zip"
    folders = [root / "ollama"]
    if os.environ.get("LOCALAPPDATA"):
        folders.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama")
    folders.extend(Path(d.strip('"')) for d in os.get_exec_path())
    if not archive.exists():
        for folder in folders:
            if folder.is_absolute() and (folder / "ollama.exe").is_file():
                return folder / "ollama.exe"
    if __package__:
        from .resources_setup import download, extract
    else:
        from resources_setup import download, extract
    download(OLLAMA_URL, archive, OLLAMA_SHA256, report, cancelled, 72, "Ollama for Windows")
    report(74, "Ollama", "Unpacking the local language service")
    extract(archive, root / "ollama", cancelled)
    exe = root / "ollama" / "ollama.exe"
    if not exe.is_file():
        raise RuntimeError("The Ollama archive did not contain the Windows executable.")
    cancelled()
    archive.unlink()
    return exe


def _available(port):
    """None means no responding Ollama. False means it is reachable but lacks the model."""
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/api/tags")
        response = connection.getresponse()
        if response.status == 200:
            models = json.loads(response.read(4_000_000)).get("models")
            if isinstance(models, list):
                return any(m.get("name") == LLM or m.get("model") == LLM for m in models)
    except (OSError, HTTPException, ValueError, AttributeError):
        pass
    finally:
        connection.close()
    return None


@contextmanager
def _local_server(exe, cancelled):
    cached = _available(11434)
    if cached is not None:
        yield 11434, cached
        return
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = dict(os.environ, OLLAMA_HOST=f"127.0.0.1:{port}", OLLAMA_NOPRUNE="1")
    child = subprocess.Popen([str(exe), "serve"], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        deadline = time.monotonic() + 60
        while child.poll() is None and time.monotonic() < deadline:
            cancelled()
            cached = _available(port)
            if cached is not None:
                yield port, cached
                return
            time.sleep(0.3)
        raise RuntimeError("Ollama could not start locally. Check the installation and retry.")
    finally:
        _stop(child)


def prepare_models(root, speech_python, report, cancelled):
    report(58, "Speech recognition", "Looking for a cached copy of Cohere Transcribe")
    _worker(speech_python, "speech", "Speech recognition", report, cancelled)
    cancelled()
    exe = _ollama_exe(root, report, cancelled)
    report(76, "Translation", f"Checking the local Ollama library for {LLM}")
    with _local_server(exe, cancelled) as (port, cached):
        if not cached:
            report(77, "Translation", f"Downloading {LLM} through Ollama")
            _worker(speech_python, str(port), "Translation", report, cancelled)
            if not _available(port):
                raise RuntimeError(f"Ollama did not find {LLM} after downloading. Please retry.")
    cancelled()
    report(94, "Translation", f"{LLM} is ready")


if __name__ == "__main__":
    if sys.argv[1] == "speech":
        _speech()
    else:
        _pull(int(sys.argv[1]))
