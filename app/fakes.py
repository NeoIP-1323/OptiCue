"""Fake speech, language model, and lookup used only by tests (SPEECH_BACKEND=fake, LLM_PROVIDER=fake, LOOKUP_BACKEND=fake).

They read scripted behaviour from FAKE_SCRIPT, a JSON file, so tests can drive every branch without models.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .audio import wav_duration


def _script() -> dict[str, Any]:
    path = os.environ.get("FAKE_SCRIPT")
    if path and Path(path).is_file():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return {}


class FakeSpeech:
    def __init__(self):
        self.released = 0

    def transcribe(self, wav: Path, work_dir: Path, progress=None, language=None, *, audio_preprocessing=True):
        s = _script().get("speech", {})
        if s.get("fail"):
            from .speech import SpeechError
            raise SpeechError(s["fail"])
        duration = wav_duration(wav)
        words = s.get("words")
        if words is None:
            words = [
                {"text": "Hello", "start": 0.0, "end": 0.4},
                {"text": "there.", "start": 0.5, "end": 0.9},
            ]
        if progress:
            progress(0.5)
            progress(1.0)
        return {"language": s.get("language", "English"), "words": words, "duration": duration}

    def release(self):
        self.released += 1

    def health(self):
        return {"reachable": True, "backend": "fake"}


class FakeLLM:
    """Script format:
    {"agent": [ {"tool": "search_title", "arguments": {...}}, ... ],
     "check": [ reply, reply, ... ] or {"default": reply},
     "translate": [ reply, ... ]}
    A reply is a dict with "cues", or a raw string.
    """

    def __init__(self):
        self.calls = {"agent": 0, "check": 0, "translate": 0}

    def chat(self, messages, *, tools=None, json_mode=False):
        script = _script()
        if script.get("llm_fail"):
            from .llm import LLMError
            raise LLMError(script["llm_fail"])
        if tools:
            steps = script.get("agent", [])
            i = self.calls["agent"]
            self.calls["agent"] += 1
            if i >= len(steps):
                return {"content": "done", "tool_calls": []}
            step = steps[i]
            if "content" in step:
                return {"content": step["content"], "tool_calls": []}
            return {"content": "", "tool_calls": [{"name": step["tool"], "arguments": step.get("arguments", {})}]}
        system = messages[0]["content"] if messages else ""
        kind = "translate" if "translate subtitle" in system else "check"
        if script.get(kind + "_fail"):
            from .llm import LLMError
            raise LLMError(script[kind + "_fail"])
        replies = script.get(kind, {"mode": "echo"})
        if isinstance(replies, dict) and replies.get("mode") == "echo" and "overrides" not in replies and "extra" not in replies and "drop" not in replies:
            return {"content": json.dumps({"cues": _echo(messages)}), "tool_calls": []}
        if isinstance(replies, dict) and replies.get("mode") != "echo":
            replies = replies.get("replies", [])
        i = self.calls[kind]
        self.calls[kind] += 1
        if not replies:
            return {"content": json.dumps({"cues": _echo(messages)}), "tool_calls": []}
        reply = replies if isinstance(replies, dict) else replies[min(i, len(replies) - 1)]
        if isinstance(reply, dict) and reply.get("mode") == "echo":
            cues = _echo(messages)
            overrides = {int(k): v for k, v in (reply.get("overrides") or {}).items()}
            for c in cues:
                if c["id"] in overrides:
                    c.update(overrides[c["id"]])
            for extra in reply.get("extra", []):
                cues.append(extra)
            for drop in reply.get("drop", []):
                cues = [c for c in cues if c["id"] != drop]
            return {"content": json.dumps({"cues": cues}), "tool_calls": []}
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return {"content": content, "tool_calls": []}

    def health(self):
        return {"reachable": True, "model_available": True, "backend": "fake"}


def _echo(messages) -> list[dict[str, Any]]:
    for m in reversed(messages):
        if m["role"] == "user":
            try:
                data = json.loads(m["content"])
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(data, dict) and "cues" in data:
                return [{"id": c["id"], "text": c["text"]} for c in data["cues"]]
    return []


class FakeLookup:
    def search(self, title, content_type=None):
        s = _script().get("lookup", {})
        if s.get("fail"):
            from .lookup import LookupError
            raise LookupError(s["fail"])
        return s.get("search", [])

    def fetch(self, ref, target_language=None):
        s = _script().get("lookup", {})
        if s.get("fail"):
            from .lookup import LookupError
            raise LookupError(s["fail"])
        pages = s.get("pages", {})
        if ref not in pages:
            from .lookup import LookupError
            raise LookupError(f"page not found: {ref}")
        page = dict(pages[ref])
        if not target_language or target_language == "none":
            page["translations"] = {}
        return page
