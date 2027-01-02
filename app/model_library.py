"""Choose the language model from Ollama or from GGUF files in models/llm.

Ollama cannot run a loose GGUF file, so a file is copied into its library the first
time it is selected. Only names found by a scan are accepted, never a caller's path.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import traceback
from contextlib import suppress
from os import environ
from pathlib import Path
from typing import Any

import httpx

from .checkpoints import atomic_text

FOLDER = Path("models/llm")
BLOCK = 4 * 1024 * 1024
_WEIGHTS = {".gguf", ".ggml", ".safetensors", ".bin", ".pt", ".pth"}
_LOCAL = {"http://127.0.0.1:11434", "http://localhost:11434"}


class ModelError(RuntimeError):
    """A message that is safe to show in the app."""


def canonical(name: str) -> str:
    return name.removesuffix(":latest")


def file_problem(path: Path) -> str | None:
    """Explain why a file cannot be used. Reads only its first bytes."""
    name = path.name.lower()
    if path.suffix.lower() != ".gguf":
        return "Not a GGUF file."
    if "mmproj" in name:
        return "This is a vision add-on, not a language model."
    if re.search(r"-\d{5}-of-\d{5}\.gguf$", name):
        return "Split into several parts. Use a single GGUF file."
    try:
        with path.open("rb") as stream:
            header = stream.read(8)
    except OSError:
        return "This file can't be read. It may still be copying."
    if len(header) < 8 or header[:4] != b"GGUF" or int.from_bytes(header[4:], "little") < 2:
        return "Damaged, incomplete or outdated GGUF file."
    return None


def ollama_name(relative: str) -> str:
    """Keep a readable name and add a short hash only when characters were replaced."""
    stem = relative[: -len(".gguf")] if relative.lower().endswith(".gguf") else relative
    slug = re.sub(r"[^a-z0-9._-]+", "-", stem.lower()).strip("-._")[:60].rstrip("-._")
    if slug != stem.lower():
        slug = (slug or "model") + "-" + hashlib.sha256(relative.encode()).hexdigest()[:6]
    return "opticue/" + slug


class ModelLibrary:
    def __init__(self, settings, folder: Path = FOLDER):
        self.settings = settings
        self.folder = folder
        self.path = settings.data_dir / "models.json"
        self.default = settings.llm_model
        self.selectable = settings.llm_provider not in {"fake", "openai"}
        self._lock = threading.Lock()
        self._task: dict[str, Any] = {"state": "idle"}
        self._saved = self._read()
        if self.selectable:
            # Older installations have no folder. A read-only container can do without it.
            with suppress(OSError):
                folder.mkdir(parents=True, exist_ok=True)
            if self._saved["selected"]:
                settings.llm_model = self._saved["selected"]

    # ---------- saved choice ----------
    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        data = data if isinstance(data, dict) else {}
        selected, imports = data.get("selected"), data.get("imports")
        return {
            "selected": selected if isinstance(selected, str) else "",
            "imports": {k: v for k, v in imports.items() if isinstance(v, dict)}
            if isinstance(imports, dict) else {},
        }

    def _write(self, **changes) -> None:
        self._saved = {**self._saved, **changes}
        try:
            atomic_text(self.path, json.dumps(self._saved, ensure_ascii=False, indent=2))
        except OSError as exc:
            raise ModelError("Couldn't save your model choice. Check the free space on this drive.") from exc

    def _activate(self, model: str) -> None:
        # Choosing the default follows LLM_MODEL again, including later changes to it.
        self._write(selected="" if canonical(model) == canonical(self.default) else model)
        self.settings.llm_model = model

    # ---------- discovery ----------
    def _installed(self) -> dict[str, int | None] | None:
        """None means Ollama did not answer, which differs from an empty library."""
        try:
            response = httpx.get(f"{self.settings.ollama_url}/api/tags", timeout=3.0)
            response.raise_for_status()
            rows = response.json()["models"]
            return {canonical(row.get("name") or row["model"]): row.get("size") for row in rows}
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _loaded(self) -> bool | None:
        try:
            response = httpx.get(f"{self.settings.ollama_url}/api/ps", timeout=2.0)
            response.raise_for_status()
            names = {canonical(row.get("name") or row["model"]) for row in response.json()["models"]}
            return canonical(self.settings.llm_model) in names
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _files(self) -> list[tuple[str, Path]]:
        try:
            return sorted(
                (path.relative_to(self.folder).as_posix(), path)
                for path in self.folder.rglob("*")
                if path.suffix.lower() in _WEIGHTS and path.is_file()
            )
        except OSError:
            return []

    def _imported(self, relative: str, path: Path, installed) -> str | None:
        """The earlier import still matches this exact file and still exists in Ollama."""
        record = self._saved["imports"].get(relative)
        if not record or not isinstance(record.get("model"), str):
            return None
        stat = path.stat()
        if record.get("size") != stat.st_size or record.get("mtime_ns") != stat.st_mtime_ns:
            return None
        return record["model"] if canonical(record["model"]) in (installed or {}) else None

    def _entries(self, installed) -> list[dict[str, Any]]:
        entries, shown = [], set()
        for relative, path in self._files():
            problem = file_problem(path)
            try:
                size = path.stat().st_size
                model = None if problem else self._imported(relative, path, installed)
            except OSError:
                continue
            if model:
                shown.add(canonical(model))
            entries.append({
                "id": "file:" + relative, "name": relative, "size": size, "source": "folder",
                "model": model, "ready": model is not None, "problem": problem,
            })
        library = [
            {"id": "ollama:" + name, "name": name, "size": size if isinstance(size, int) else None,
             "source": "ollama", "model": name, "ready": True, "problem": None}
            for name, size in sorted((installed or {}).items()) if name not in shown
        ]
        return library + entries

    def describe(self) -> dict[str, Any]:
        current = self.settings.llm_model
        result = {
            "provider": self.settings.llm_provider, "selectable": self.selectable,
            "current": None, "current_name": current or None, "loaded": None,
            "reachable": True, "models": [], "task": dict(self._task),
        }
        if not self.selectable:
            return result
        installed = self._installed()
        entries = self._entries(installed)
        active = next((e for e in entries if e["model"] and canonical(e["model"]) == canonical(current)), None)
        if active is None and current:
            # Keep a removed model visible. Never replace the user's choice silently.
            active = {"id": "ollama:" + canonical(current), "name": canonical(current), "size": None,
                      "source": "ollama", "model": current, "ready": False,
                      "problem": None if installed is None else "No longer installed in Ollama."}
            entries.insert(0, active)
        for entry in entries:
            model = entry.pop("model")
            entry["default"] = bool(model and self.default and canonical(model) == canonical(self.default))
        if active:
            result.update(current=active["id"], current_name=active["name"])
        result.update(models=entries, reachable=installed is not None,
                      loaded=self._loaded() if installed is not None and current else None)
        return result

    # ---------- selection ----------
    def select(self, choice: str) -> bool:
        """Switch now and return True, or start importing a new file and return False."""
        if not self.selectable:
            raise ModelError("The language model is set by your provider in .env.")
        with self._lock:
            if self._task["state"] == "running":
                raise ModelError("Another model is still being imported. Wait for it to finish.")
            installed = self._installed()
            if installed is None:
                raise ModelError("Couldn't reach Ollama. Start it and try again.")
            entry = next((e for e in self._entries(installed) if e["id"] == choice), None)
            if entry is None:
                raise ModelError("That model is no longer available. Refresh the list.")
            if entry["problem"]:
                raise ModelError(entry["problem"])
            if entry["model"]:
                self._require_text_model(entry["model"])
                self._activate(entry["model"])
                self._task = {"state": "idle"}
                return True
            relative = entry["name"]
            self._task = {"state": "running", "name": relative, "percent": 0, "detail": "Checking the file"}
            threading.Thread(target=self._import, args=(relative, self.folder / relative),
                             name="model-import", daemon=True).start()
            return False

    def _require_text_model(self, model: str) -> None:
        try:
            response = httpx.post(f"{self.settings.ollama_url}/api/show", json={"model": model}, timeout=15.0)
            response.raise_for_status()
            abilities = response.json().get("capabilities")
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise ModelError("Ollama couldn't open this model. It may be damaged or need a newer Ollama.") from exc
        # Older Ollama versions do not report capabilities.
        if isinstance(abilities, list) and abilities and "completion" not in abilities:
            raise ModelError("This model can't write text. Choose a chat or instruct model.")

    # ---------- import ----------
    def _report(self, percent: float, detail: str) -> None:
        self._task = {**self._task, "percent": round(percent), "detail": detail}

    def _import(self, relative: str, path: Path) -> None:
        try:
            self._activate(self._copy_to_ollama(relative, path))
            self._task = {"state": "done", "name": relative}
            return
        except ModelError as exc:
            message = str(exc)
        except httpx.HTTPError:
            message = "Lost the connection to Ollama while importing. Check it and try again."
        except OSError:
            message = "Couldn't read the model file. Check that it finished copying."
        except Exception:  # noqa: BLE001 - keep the previous model and report the failure
            traceback.print_exc()
            message = "The import failed. See the API log for details."
        self._task = {"state": "failed", "name": relative, "error": message}

    def _check_space(self, size: int) -> None:
        if self.settings.ollama_url not in _LOCAL:
            return
        target = Path(environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
        while not target.exists() and target != target.parent:
            target = target.parent
        with suppress(OSError):
            free = shutil.disk_usage(target).free
            if free < size + 1024**3:
                raise ModelError(f"Ollama needs about {size / 1e9 + 1:.0f} GB free to import this model. "
                                 f"Only {free / 1e9:.0f} GB is available.")

    def _copy_to_ollama(self, relative: str, path: Path) -> str:
        base = self.settings.ollama_url
        before = path.stat()
        size = before.st_size
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            done = 0
            while block := stream.read(BLOCK):
                digest.update(block)
                done += len(block)
                self._report(45 * done / size, "Checking the file")
        blob = "sha256:" + digest.hexdigest()

        if httpx.head(f"{base}/api/blobs/{blob}", timeout=30.0).status_code != 200:
            self._check_space(size)

            def body():
                sent = 0
                with path.open("rb") as stream:
                    while block := stream.read(BLOCK):
                        yield block
                        sent += len(block)
                        self._report(45 + 45 * sent / size, "Copying into Ollama")

            # Ollama verifies the checksum before it answers, so allow a long read.
            response = httpx.post(f"{base}/api/blobs/{blob}", content=body(),
                                  headers={"Content-Length": str(size)},
                                  timeout=httpx.Timeout(60.0, read=900.0))
            if response.status_code not in (200, 201):
                raise ModelError("Ollama rejected the file. Check its free space and try again.")
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (size, before.st_mtime_ns):
            raise ModelError("The file changed during the import. Wait until it finishes copying.")

        self._report(92, "Setting up the model")
        model = ollama_name(relative)
        response = httpx.post(f"{base}/api/create", timeout=900.0,
                              json={"model": model, "files": {path.name: blob}, "stream": False})
        if response.status_code != 200:
            raise ModelError("Ollama can't use this GGUF file. It may be damaged or need a newer Ollama.")
        try:
            self._require_text_model(model)
        except ModelError:
            with suppress(httpx.HTTPError):
                httpx.request("DELETE", f"{base}/api/delete", json={"model": model}, timeout=30.0)
            raise
        self._write(imports={**self._saved["imports"], relative: {
            "model": model, "size": size, "mtime_ns": before.st_mtime_ns,
        }})
        return model
