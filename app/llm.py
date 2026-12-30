"""Language model clients: Ollama (default) or any OpenAI-compatible server. Model name is configurable."""
from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Protocol

import httpx

from . import cancellation, progress

FENCE = chr(96) * 3


class LLMError(RuntimeError):
    pass


class LLMReplyError(LLMError):
    """The provider answered but did not return a usable completion."""


def can_reduce_request(error: Exception) -> bool:
    """Only size and decoding failures can benefit from a smaller batch."""
    reason = str(error).casefold()
    return any(token in reason for token in ("context", "too many tokens", "repeat", "truncated output"))


def estimate_tokens(text: str) -> int:
    ascii_chars = sum(ch.isascii() for ch in text)
    return math.ceil(ascii_chars / 3.2 + (len(text) - ascii_chars) * 1.1)


def context_required(messages, tools=None, schema=None, num_predict=None) -> int:
    # Include tool descriptions, structured output instructions and room for
    # generation. This conservative estimate works without loading a tokenizer.
    prompt = json.dumps([messages, tools, schema], ensure_ascii=False)
    tokens = estimate_tokens(prompt)
    return tokens + (num_predict or max(1024, min(4096, int(tokens * .6)))) + 128


def _context_size(messages, tools, schema, num_predict, preferred=None) -> int:
    required = context_required(messages, tools, schema, num_predict)
    if preferred and required <= preferred <= 32768:
        return preferred
    for size in (4096, 8192, 16384, 32768):
        if size >= required:
            return size
    # The caller can halve this window before a provider silently drops its
    # earliest cues. A service outage follows a different recovery path.
    raise LLMError("estimated context limit exceeded (32768 tokens)")


def _post_model(url, **kwargs):
    """Retry an explicitly temporary provider error once, respecting any longer delay."""
    try:
        response = cancellation.request("POST", url, **kwargs)
        if response.status_code in (429, 503):
            try:
                delay = float(getattr(response, "headers", {}).get("retry-after", 1))
            except (ValueError, TypeError):
                return response
            if 0 <= delay <= 5:
                progress.note_retry()
                cancellation.sleep(delay)
                response = cancellation.request("POST", url, **kwargs)
        return response
    except httpx.HTTPError as exc:
        raise LLMError(f"cannot reach language model ({type(exc).__name__})") from exc


def _response_object(response):
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMReplyError("language model returned malformed JSON") from exc
    if not isinstance(data, dict):
        raise LLMReplyError("language model returned a malformed response")
    return data


def _chat_message(msg):
    if not isinstance(msg, dict):
        raise LLMReplyError("language model returned a malformed message")
    calls = []
    tool_calls = msg.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        raise LLMReplyError("language model returned malformed tool calls")
    for call in tool_calls:
        fn = call.get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict):
            raise LLMReplyError("language model returned a malformed tool call")
        calls.append({"name": fn.get("name", ""), "arguments": _parse_args(fn.get("arguments"))})
    return {"content": msg.get("content") or "", "tool_calls": calls}


class LLM(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
    ) -> dict[str, Any]:
        """Return {'content': str, 'tool_calls': [{'name': str, 'arguments': dict}]}."""
        ...


def _parse_args(args: Any) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            value = json.loads(args)
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _desktop_server_alive() -> bool:
    """Only the native launcher which spawned Ollama supplies this process ID."""
    pid = os.getenv("SUBTITLE_OWNED_OLLAMA_PID", "")
    if os.name != "nt" or not pid.isdecimal() or len(pid) > 10:
        return False
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


class OllamaClient:
    def __init__(self, base_url: str, model: str, timeout: float = 600.0, temperature: float = 0.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.request_count = 0

    def subtitle_context(self) -> int:
        """Inspect the selected model once per pass without loading it for inference."""
        # Reuse the current allocation when possible. Changing num_ctx between
        # short and long requests can make Ollama reload the same model.
        try:
            response = cancellation.request("GET", f"{self.base_url}/api/ps", timeout=2.0)
            if response.status_code == 200:
                for model in response.json().get("models", []):
                    name = model.get("name") or model.get("model") or ""
                    size = model.get("context_length")
                    if (name.removesuffix(":latest") == self.model.removesuffix(":latest")
                            and type(size) is int and size > 0):
                        return min(size, 32768)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        try:
            response = cancellation.request("POST", f"{self.base_url}/api/show", json={"model": self.model}, timeout=2.0)
            if response.status_code == 200:
                details = response.json()
                info = details.get("model_info") or {}
                arch = info.get("general.architecture")
                limit = info.get(f"{arch}.context_length")
                # Training capacity alone is not a reason to allocate all that VRAM.
                setting = re.search(r"(?m)^\s*num_ctx\s+([1-9]\d*)\b", details.get("parameters", ""))
                size = min(int(setting.group(1)), 32768) if setting else 4096
                return min(size, limit) if type(limit) is int and limit > 0 else size
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        return 4096

    def release_owned_model(self) -> None:
        """Best-effort cleanup after generation, never stop an external service."""
        if self.base_url not in {"http://127.0.0.1:11434", "http://localhost:11434"}:
            return
        if not self.model or not _desktop_server_alive():
            return
        try:
            httpx.post(f"{self.base_url}/api/generate",
                       json={"model": self.model, "keep_alive": 0, "stream": False},
                       timeout=1.0 if cancellation.requested() else 5.0, trust_env=False).raise_for_status()
        except httpx.HTTPError:
            # The server's own expiry remains in effect if cleanup is unavailable.
            pass

    def chat(self, messages, *, tools=None, json_mode=False, num_ctx=None, num_predict=None, schema=None):
        if not self.model:
            raise LLMError("LLM_MODEL is not set. Set it to a model pulled in Ollama.")
        pinned = num_ctx is not None
        num_ctx = _context_size(messages, tools, schema, num_predict, num_ctx)
        self.request_count += 1
        options: dict[str, Any] = {"temperature": self.temperature}
        options["num_ctx"] = num_ctx
        if num_predict:
            options["num_predict"] = int(num_predict)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            # Avoid spending the inference budget on hidden model reasoning.
            "think": False,
            "options": options,
        }
        if tools:
            body["tools"] = tools
        if schema is not None:
            body["format"] = schema
        elif json_mode:
            body["format"] = "json"
        url = f"{self.base_url}/api/chat"
        r = _post_model(url, json=body, timeout=self.timeout)
        # One local correction per request. Larger windows are then reduced by
        # the caller instead of increasing the model size again on every retry.
        if r.status_code != 200 and "repeat" in (r.text or "").lower():
            progress.note_retry()
            body["options"] = {**options, "repeat_penalty": 1.3, "repeat_last_n": 256,
                               "temperature": max(float(self.temperature), 0.2),
                               "num_predict": int(num_predict or 2048)}
            r = _post_model(url, json=body, timeout=self.timeout)
        elif not pinned and r.status_code == 400 and "context length" in (r.text or "").lower() and num_ctx < 32768:
            progress.note_retry()
            body["options"] = {**options, "num_ctx": min(32768, num_ctx * 2)}
            r = _post_model(url, json=body, timeout=self.timeout)
        if r.status_code != 200:
            raise LLMError(f"Ollama returned {r.status_code}: {r.text[:300]}")
        data = _response_object(r)
        if data.get("done_reason") == "length":
            raise LLMReplyError("truncated output from Ollama")
        return {**_chat_message(data.get("message")), "done_reason": data.get("done_reason")}

    def health(self) -> dict[str, Any]:
        try:
            r = httpx.get(f"{self.base_url}/api/tags", timeout=5.0)
            names = [m.get("name") for m in r.json().get("models", [])]
            return {"reachable": r.status_code == 200, "model_available": any(
                n and (n == self.model or n.split(":")[0] == self.model) for n in names)}
        except Exception:
            return {"reachable": False, "model_available": False}


class OpenAICompatibleClient:
    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 600.0, temperature: float = 0.0):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.temperature = temperature

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def subtitle_context(self) -> int:
        return 4096

    def chat(self, messages, *, tools=None, json_mode=False, num_ctx=None, num_predict=None):
        if not self.model:
            raise LLMError("LLM_MODEL is not set.")
        _context_size(messages, tools, None, num_predict, num_ctx)
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature}
        if num_predict:
            body["max_tokens"] = num_predict
        if tools:
            body["tools"] = tools
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        # Each compatibility adjustment can run at most once, in either order.
        while True:
            r = _post_model(f"{self.base_url}/chat/completions", json=body, headers=self._headers(), timeout=self.timeout)
            if r.status_code != 400:
                break
            error = r.text or ""
            if "response_format" in body and "response_format" in error:
                # The prompts already require JSON and extract_json validates it.
                body.pop("response_format")
            elif "max_tokens" in body and "max_tokens" in error and "max_completion_tokens" in error:
                body["max_completion_tokens"] = body.pop("max_tokens")
            else:
                break
            progress.note_retry()
        if r.status_code != 200:
            raise LLMError(f"language model returned {r.status_code}: {r.text[:300]}")
        choices = _response_object(r).get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMReplyError("language model did not return a completion")
        if choices[0].get("finish_reason") == "length":
            raise LLMReplyError("truncated output from provider")
        return _chat_message(choices[0].get("message"))

    def health(self) -> dict[str, Any]:
        try:
            r = httpx.get(f"{self.base_url}/models", headers=self._headers(), timeout=5.0)
            names = [m.get("id") for m in r.json().get("data", [])]
            return {"reachable": r.status_code == 200, "model_available": self.model in names}
        except Exception:
            return {"reachable": False, "model_available": False}


_KEYS = r"flags|changes|cues|id|text|original|corrected|reason"
_BAD_KEY = re.compile(r'"(' + _KEYS + r')"??\s*\[\]\s*"??\s*:')
_BAD_KEY_NO_COLON = re.compile(r'"(' + _KEYS + r')\[\]\s*(?=[,}\]])')
_MISSING_KEY_QUOTE = re.compile(r'"(' + _KEYS + r')\s*:')
_TRAILING_COMMA = re.compile(r",\s*([}\]])")


def _repair_json(text: str) -> str:
    """Fix keys the local model sometimes writes badly, such as \"flags[]\" or \"flags:\"."""
    text = _BAD_KEY.sub(r'"\1":', text)
    text = _BAD_KEY_NO_COLON.sub(r'"\1":[]', text)
    text = _MISSING_KEY_QUOTE.sub(r'"\1":', text)
    text = _TRAILING_COMMA.sub(r"\1", text)
    return text


def _escape_controls_in_strings(text: str) -> str:
    out = []
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                out.append(ch)
                escape = False
                continue
            if ch == "\\":
                out.append(ch)
                escape = True
                continue
            if ch == '"':
                in_string = False
                out.append(ch)
                continue
            if ch == "\n":
                out.append("\\n")
                continue
            if ch == "\r":
                out.append("\\r")
                continue
            if ch == "\t":
                out.append("\\t")
                continue
            out.append(ch)
            continue
        if ch == '"':
            in_string = True
        out.append(ch)
    return "".join(out)


def _try_load(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _drop_extra_closers(text: str) -> Any:
    """If the reply has one extra closing brace or bracket, drop it only when that makes valid JSON."""
    closers = [i for i, ch in enumerate(text) if ch in "}]"]
    for i in reversed(closers):
        candidate = text[:i] + text[i + 1:]
        loaded = _try_load(candidate)
        if loaded is not None:
            return loaded
    return None


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences, surrounding text, and common malformations."""
    text = (text or "").strip()
    if text.startswith(FENCE):
        text = text.strip(chr(96)).strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    candidates = [text]
    repaired = _repair_json(text)
    if repaired != text:
        candidates.append(repaired)
    for base in list(candidates):
        escaped = _escape_controls_in_strings(base)
        if escaped != base:
            candidates.append(escaped)
    for candidate in candidates:
        loaded = _try_load(candidate)
        if loaded is not None:
            return loaded
        for opener, closer in (("{", "}"), ("[", "]")):
            start = candidate.find(opener)
            end = candidate.rfind(closer)
            if start != -1 and end > start:
                sliced = candidate[start:end + 1]
                loaded = _try_load(sliced)
                if loaded is not None:
                    return loaded
                loaded = _drop_extra_closers(sliced)
                if loaded is not None:
                    return loaded
        loaded = _drop_extra_closers(candidate)
        if loaded is not None:
            return loaded
    raise ValueError("model reply is not valid JSON")
