"""Provider checks are isolated from inference and from real model services."""
from unittest.mock import Mock

import httpx
import pytest

from conftest import upload


def response(status=200, **body):
    return httpx.Response(status, json=body, request=httpx.Request("GET", "https://test.invalid"))


def test_ollama_inventory_before_translation_and_retry(make_client, sample_video, monkeypatch):
    client = make_client(START_WORKER="false", LLM_PROVIDER="ollama", LLM_MODEL="demo",
                         OLLAMA_URL="http://127.0.0.1:11434", OPENAI_API_KEY="never-sent")
    get = Mock(return_value=response(models=[{"name": "demo:latest"}]))
    monkeypatch.setattr("app.main.httpx.get", get)
    health = client.get("/api/v1/health").json()
    assert health["llm_model"] == "demo" and health["local_ollama"]
    assert health["ffmpeg_ready"] and health["ffprobe_ready"]
    get.assert_not_called()
    result = upload(client, sample_video, target="en")
    assert result.status_code == 202
    get.assert_called_once_with("http://127.0.0.1:11434/api/tags", headers={}, timeout=3.0)
    jid = result.json()["job_id"]
    db = client.app.state.db
    db.update_job(jid, status="failed", error="already failed")
    get.return_value = response(models=[{"name": "different"}])
    assert client.post(f"/api/v1/jobs/{jid}/retry").status_code == 503
    assert db.get_job(jid)["status"] == "failed"
    assert db.get_job(jid)["error"] == "already failed"


@pytest.mark.parametrize("provider,reply,expected", [
    ("ollama", response(models=[]), 503),
    ("ollama", httpx.ConnectError("private server address"), 503),
    ("ollama", response(data=[]), 503),
    ("openai", response(data=[{"id": "demo"}]), 202),
    ("openai", response(data=[{"id": "other"}]), 503),
    ("openai", response(401, detail="private server address"), 503),
    ("openai", response(404), 202),  # Some chat-compatible servers omit /models.
])
def test_provider_check_does_not_queue_when_unavailable(
        make_client, sample_video, monkeypatch, provider, reply, expected):
    client = make_client(START_WORKER="false", LLM_PROVIDER=provider, LLM_MODEL="demo",
                         OLLAMA_URL="https://test.invalid", OPENAI_BASE_URL="https://test.invalid/v1",
                         OPENAI_API_KEY="private-credential")
    get = Mock(side_effect=[reply])
    monkeypatch.setattr("app.main.httpx.get", get)
    assert not client.get("/api/v1/health").json()["local_ollama"]
    result = upload(client, sample_video, target="en")
    assert result.status_code == expected
    assert "private" not in result.text
    if expected == 503:
        assert client.app.state.db.list_jobs() == []
        assert not list((client.app.state.settings.data_dir / "jobs").glob("job_*"))
    if provider == "openai":
        get.assert_called_once_with("https://test.invalid/v1/models", timeout=3.0,
                                    headers={"Authorization": "Bearer private-credential"})
    else:
        get.assert_called_once_with("https://test.invalid/api/tags", headers={}, timeout=3.0)


def test_only_translation_requires_a_model(make_client, sample_video, monkeypatch):
    client = make_client(START_WORKER="false", LLM_PROVIDER="ollama", LLM_MODEL="")
    get = Mock(side_effect=AssertionError("unexpected provider check"))
    monkeypatch.setattr("app.main.httpx.get", get)
    for source, target in [("auto", "none"), ("en", "en"), ("zh-Hans", "zh-Hant")]:
        result = client.post("/api/v1/jobs", files={"file": ("clip.mp4", sample_video.read_bytes())},
                             data={"spoken_language": source, "target_language": target,
                                   "research_enabled": "false", "review_mode": "off"})
        assert result.status_code == 202, result.text
    assert upload(client, sample_video, target="ja").status_code == 503
    get.assert_not_called()
