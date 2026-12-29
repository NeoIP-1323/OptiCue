"""Run explicitly to check the Docker web service without the local jobs, .env or models."""
from __future__ import annotations

import io
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import uuid
import wave

import httpx


ROOT = Path(__file__).resolve().parents[1]
OVERRIDE = """services:
  subtitle-api:
    env_file: !reset []
    environment:
      SPEECH_BACKEND: fake
      LLM_PROVIDER: fake
      LOOKUP_BACKEND: fake
    healthcheck:
      interval: 3s
      start_period: 3s
"""


def check_api(url: str) -> None:
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(64000))
    with httpx.Client(base_url=url, timeout=10, trust_env=False) as api:
        health = api.get("/api/v1/health").raise_for_status().json()
        if health["speech_backend"] != "fake" or health["llm_provider"] != "fake":
            raise RuntimeError("Unexpected backend. Stopping before upload.")
        assert "target_language" in api.get("/").raise_for_status().text
        job = api.post("/api/v1/jobs", files={"file": ("clip.wav", audio.getvalue(), "audio/wav")})
        path = "/api/v1/jobs/" + job.raise_for_status().json()["job_id"]
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            state = api.get(path).raise_for_status().json()
            if state["status"] in {"done", "failed"}:
                break
            time.sleep(.2)
        assert state["status"] == "done" and state["percent"] == 100, state
        assert api.get(path + "/cues?include_words=true").raise_for_status().json()["cues"][0]["words"]
        for fmt in ("srt", "vtt"):
            assert "-->" in api.get(path + "/subtitles?format=" + fmt).raise_for_status().text
    print("Container health, web page, worker, FFmpeg, word times and SRT/VTT passed.")


def main() -> None:
    project = "itp4258check" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as temp:
        override = Path(temp) / "smoke.yml"
        override.write_text(OVERRIDE, encoding="utf-8")
        empty = Path(temp) / "empty.env"
        empty.touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, SUBTITLE_HTTP_PORT=str(port))
        command = ["docker", "compose", "--env-file", str(empty), "-p", project,
                   "-f", str(ROOT / "docker-compose.yml"), "-f", str(override)]

        def compose(*args: str) -> None:
            subprocess.run([*command, *args], cwd=ROOT, env=env, check=True)

        compose("config", "--quiet")
        try:
            compose("up", "--build", "--wait", "--wait-timeout", "60")
            compose("exec", "-T", "subtitle-api", "python", "-c",
                    "from pathlib import Path; p=Path('/data/subtitle.db'); "
                    "assert p.is_file() and p.stat().st_uid == 10001; "
                    "assert not any(Path('/srv', n).exists() for n in "
                    "('.env', 'archive', 'desktop', 'logs', 'data', 'tests'))")
            check_api(f"http://127.0.0.1:{port}")
        finally:
            # Only this invocation's random Compose project owns these disposable resources.
            compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    main()
