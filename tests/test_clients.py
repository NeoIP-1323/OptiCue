import json

from conftest import upload, wait_done
from test_api import WORDS


def test_queued_job_download_is_409(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}}, START_WORKER="false")
    r = upload(client, sample_video)
    job_id = r.json()["job_id"]
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["status"] == "queued" and job["stage"] == "uploaded" and job["percent"] == 0.0
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt").status_code == 409
    assert client.get(f"/api/v1/jobs/{job_id}/background").status_code == 404
    client.app.state.pipeline.run_job(job_id)
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["status"] == "done" and job["percent"] == 100.0
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt").status_code == 200


def test_background_not_ready_before_research(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}}, START_WORKER="false")
    job_id = upload(client, sample_video, title="X").json()["job_id"]
    assert client.get(f"/api/v1/jobs/{job_id}/background").status_code == 404


def test_speech_server_health_without_loading_models():
    from fastapi.testclient import TestClient
    from speech_server.server import app

    r = TestClient(app).get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["loaded"] is False
    assert body["model"] == "Qwen/Qwen3-ASR-1.7B"
    assert body["aligner"] == "Qwen/Qwen3-ForcedAligner-0.6B"


def test_live_wikipedia_lookup():
    from app.lookup import LookupError, WikipediaLookup

    lk = WikipediaLookup()
    try:
        results = lk.search("Final Fantasy VII")
    except LookupError as exc:
        import pytest
        pytest.skip(f"lookup unavailable: {exc}")
    assert any(r["title"] == "Final Fantasy VII" for r in results)
    src = lk.fetch("wiki:Final Fantasy VII", "zh-Hant")
    assert "Cloud" in src["text"]
    assert any("Cloud" in c for c in src["characters"])
    assert src["translations"]["characters"]


def test_http_speech_client_offsets_chunks(tmp_path, monkeypatch):
    """The HTTP speech client shifts chunk timestamps and reports progress."""
    import subprocess
    import wave
    from app import speech as speech_mod
    from app.speech import HttpSpeechClient

    wav = tmp_path / "long.wav"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "sine=frequency=300:duration=150", "-ac", "1", "-ar", "16000", str(wav)], check=True)
    calls = []

    class Resp:
        status_code = 200
        text = ""
        def json(self):
            return {"language": "English", "text": "hi", "words": [{"text": "hi", "start": 1.0, "end": 1.5}]}

    def fake_post(url, files=None, data=None, timeout=None):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(speech_mod.httpx, "post", fake_post)
    progress = []
    out = HttpSpeechClient("http://speech", chunk_seconds=60).transcribe(wav, tmp_path, progress.append)
    assert len(calls) >= 2
    starts = [w["start"] for w in out["words"]]
    assert starts[0] == 1.0
    assert starts[1] > 30
    assert progress[-1] == 1.0
    assert out["language"] == "English"


def test_http_speech_client_forwards_requested_language(tmp_path, monkeypatch):
    """Explicitly chosen spoken language is sent on the very first chunk rather than wiped."""
    import wave
    from app import speech as speech_mod
    from app.speech import HttpSpeechClient

    wav = tmp_path / "short.wav"
    with wave.open(str(wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 16000)

    sent_data = []

    class Resp:
        status_code = 200
        text = ""
        def json(self):
            return {"language": "Japanese", "text": "テスト", "words": [{"text": "テスト", "start": 0.0, "end": 0.5}]}

    def fake_post(url, files=None, data=None, timeout=None):
        sent_data.append(dict(data or {}))
        return Resp()

    monkeypatch.setattr(speech_mod.httpx, "post", fake_post)
    out = HttpSpeechClient("http://speech", chunk_seconds=60).transcribe(wav, tmp_path, language="Japanese")
    assert sent_data == [{"language": "Japanese"}]
    assert out["language"] == "Japanese"


def test_ollama_client_parses_tool_calls(monkeypatch):
    from app import llm as llm_mod
    from app.llm import OllamaClient

    class Resp:
        status_code = 200
        text = ""
        def json(self):
            return {"message": {"content": "", "tool_calls": [
                {"function": {"name": "search_title", "arguments": {"title": "A"}}}]}}

    sent = {}

    def fake_post(url, json=None, timeout=None):
        sent["url"] = url
        sent["json"] = json
        return Resp()

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    out = OllamaClient("http://ollama:11434", "my-model").chat([{"role": "user", "content": "x"}], tools=[{"type": "function"}])
    assert sent["url"].endswith("/api/chat")
    assert sent["json"]["model"] == "my-model"
    assert out["tool_calls"] == [{"name": "search_title", "arguments": {"title": "A"}}]


def test_openai_compatible_client(monkeypatch):
    from app import llm as llm_mod
    from app.llm import OpenAICompatibleClient

    class Resp:
        status_code = 200
        text = ""
        def json(self):
            return {"choices": [{"message": {"content": "{\"cues\": []}"}}]}

    sent = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        sent["url"] = url
        return Resp()

    monkeypatch.setattr(llm_mod.httpx, "post", fake_post)
    out = OpenAICompatibleClient("http://localhost:1234/v1", "local-model").chat([{"role": "user", "content": "x"}], json_mode=True)
    assert sent["url"].endswith("/chat/completions")
    assert out["content"] == "{\"cues\": []}"
