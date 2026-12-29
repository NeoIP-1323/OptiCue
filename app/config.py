"""Runtime configuration. Everything is read from environment variables (or .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return _str(name, "true" if default else "false").lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    data_dir: Path = Path("./data")
    # Speech: "http" calls the local speech server (speech_server/server.py). "fake" is for tests only.
    speech_backend: str = "http"
    speech_url: str = "http://127.0.0.1:8100"
    speech_timeout: float = 1800.0
    speech_chunk_seconds: float = 60.0
    speech_language: str = ""  # optional forced spoken language, e.g. "English"
    # Language model: "ollama", "openai" (any OpenAI-compatible server), or "fake" (tests only).
    llm_provider: str = "ollama"
    llm_model: str = ""
    ollama_url: str = "http://127.0.0.1:11434"
    openai_base_url: str = "http://127.0.0.1:1234/v1"
    openai_api_key: str = ""
    llm_timeout: float = 600.0
    llm_temperature: float = 0.0
    # Lookup
    lookup_backend: str = "wikipedia"  # or "fake" in tests
    lookup_timeout: float = 20.0
    lookup_user_agent: str = "OptiCue/1.0 (https://en.wikipedia.org/wiki/Special:ApiFeatureUsage; student project)"
    # Pipeline tuning
    window_size: int = 8
    context_size: int = 2
    max_agent_tool_calls: int = 6
    monitor_target: float = 0.10
    max_line_chars: int = 42
    max_cue_seconds: float = 7.0
    min_cue_seconds: float = .5
    max_reading_cps: float = 25.
    phrase_pause_seconds: float = .7
    max_upload_mb: int = 2048
    start_worker: bool = True
    extra: dict = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "subtitle.db"


def load_settings() -> Settings:
    _load_dotenv(Path(os.environ.get("ENV_FILE", ".env")))
    return Settings(
        data_dir=Path(_str("DATA_DIR", "./data")),
        speech_backend=_str("SPEECH_BACKEND", "http").lower(),
        speech_url=_str("SPEECH_URL", "http://127.0.0.1:8100").rstrip("/"),
        speech_timeout=_float("SPEECH_TIMEOUT", 1800.0),
        speech_chunk_seconds=_float("SPEECH_CHUNK_SECONDS", 60.0),
        speech_language=_str("SPEECH_LANGUAGE", ""),
        llm_provider=_str("LLM_PROVIDER", "ollama").lower(),
        llm_model=_str("LLM_MODEL", ""),
        ollama_url=_str("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/"),
        openai_base_url=_str("OPENAI_BASE_URL", "http://127.0.0.1:1234/v1").rstrip("/"),
        openai_api_key=_str("OPENAI_API_KEY", ""),
        llm_timeout=_float("LLM_TIMEOUT", 600.0),
        llm_temperature=_float("LLM_TEMPERATURE", 0.0),
        lookup_backend=_str("LOOKUP_BACKEND", "wikipedia").lower(),
        lookup_timeout=_float("LOOKUP_TIMEOUT", 20.0),
        window_size=max(1, _int("CHECK_WINDOW_SIZE", 8)),
        context_size=max(0, _int("CHECK_CONTEXT_SIZE", 2)),
        max_agent_tool_calls=max(1, _int("MAX_AGENT_TOOL_CALLS", 6)),
        monitor_target=_float("MONITOR_TARGET", 0.10),
        max_line_chars=_int("MAX_LINE_CHARS", 42),
        max_cue_seconds=_float("MAX_CUE_SECONDS", 7.0),
        min_cue_seconds=_float("MIN_CUE_SECONDS", .5),
        max_reading_cps=_float("MAX_READING_CPS", 25.),
        phrase_pause_seconds=_float("PHRASE_PAUSE_SECONDS", .7),
        max_upload_mb=_int("MAX_UPLOAD_MB", 2048),
        start_worker=_bool("START_WORKER", True),
    )
