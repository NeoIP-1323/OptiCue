import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory):
    path = tmp_path_factory.mktemp("media") / "clip.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=160x120:d=4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path),
    ], check=True)
    return path


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    clients = []

    def _make(script: dict | None = None, **env):
        script_path = tmp_path / f"script_{len(clients)}.json"
        script_path.write_text(json.dumps(script or {}), encoding="utf-8")
        monkeypatch.setenv("FAKE_SCRIPT", str(script_path))
        monkeypatch.setenv("SPEECH_BACKEND", "fake")
        monkeypatch.setenv("LLM_PROVIDER", "fake")
        monkeypatch.setenv("LOOKUP_BACKEND", "fake")
        monkeypatch.setenv("DATA_DIR", str(tmp_path / f"data_{len(clients)}"))
        monkeypatch.setenv("START_WORKER", "true")
        for k, v in env.items():
            monkeypatch.setenv(k, str(v))
        from fastapi.testclient import TestClient
        from app.config import load_settings
        from app.main import create_app

        client = TestClient(create_app(load_settings()))
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


def upload(client, video: Path, title: str | None = None, target: str = "none"):
    data = {"target_language": target}
    if title is not None:
        data["title"] = title
    with video.open("rb") as fh:
        r = client.post("/api/v1/jobs", files={"file": (video.name, fh, "video/mp4")}, data=data)
    return r


def wait_done(client, job_id: str, timeout: float = 30.0):
    deadline = time.time() + timeout
    seen = []
    while time.time() < deadline:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        seen.append((job["stage"], job["percent"]))
        if job["status"] in {"done", "failed"}:
            job["_seen"] = seen
            return job
        time.sleep(0.05)
    raise AssertionError(f"job did not finish: {seen[-5:]}")
