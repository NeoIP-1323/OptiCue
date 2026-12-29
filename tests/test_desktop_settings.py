"""Desktop request boundaries, cross-window AI scheduling and idle model cleanup."""
import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import now
from app.llm import OllamaClient


def test_local_generation_options_are_validated_and_persisted(make_client, sample_video):
    app = make_client(START_WORKER="false").app
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        assert local.get("/api/v1/health").json()["generation_options"] is True
        request = dict(local_path=str(sample_video), target_language="none",
                       research_enabled="false", release_models="true", review_mode="off")
        assert local.post("/api/v1/jobs", data={**request, "review_mode": "typo"}).status_code == 422
        result = local.post("/api/v1/jobs", data=request)
        assert result.status_code == 202
        job_id = result.json()["job_id"]
        status = local.get(f"/api/v1/jobs/{job_id}").json()
        assert status["planned_stages"] == ["extracting", "preprocessing", "transcribing"]
        assert status["review_mode"] == "off" and not status["research_enabled"]
        assert app.state.db.get_job(job_id)["release_models"] == 1


def test_editor_request_is_local_and_protected_from_generation(make_client, monkeypatch):
    app = make_client(START_WORKER="false").app
    db = app.state.db
    db.create_job({"job_id": "job_edit", "status": "done", "stage": "done", "percent": 100,
                   "title": "Test", "target_language": "none", "spoken_language": "English",
                   "created_at": now(), "updated_at": now()})
    pipeline = app.state.pipeline
    changes = [{"id": 100, "text": "Hello Leo", "reason": "Use the supplied name."}]
    chat = Mock(return_value={"content": json.dumps({"changes": changes})})
    monkeypatch.setattr(pipeline.llm, "chat", chat)
    batch = {"instruction": "Use Leo throughout", "version": "original",
             "lines": [{"id": 100, "text": "Hello Lee", "source": "Hello Lee", "editable": True}]}
    path = "/api/v1/jobs/job_edit/assistant"
    with TestClient(app, client=("192.0.2.1", 61000)) as remote:
        assert remote.post(path, json=batch).status_code == 403
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        assert local.post(path, json={**batch, "version": "translated"}).status_code == 404
        with pipeline.generation_context({}):
            assert local.post(path, json=batch).status_code == 409
        chat.assert_not_called()
        assert local.post(path, json=batch).json() == {"changes": changes}
        assert db.get_cues("job_edit") == []
        chat.return_value = {"content": "invalid"}
        assert local.post(path, json=batch).status_code == 502
        chat.return_value = {"content": '{"changes":[]}'}
        assert local.post(path, json=batch).json() == {"changes": []}


@pytest.mark.parametrize("owned,enabled,used", [
    (True, True, True), (True, False, True), (False, True, True), (True, True, False),
])
def test_only_a_model_used_by_this_job_on_an_owned_server_may_be_released(
        make_client, monkeypatch, owned, enabled, used):
    import app.llm
    requests = []

    def post(url, **kwargs):
        requests.append((url, kwargs["json"]))
        return httpx.Response(200, request=httpx.Request("POST", url), json={"message": {"content": "done"}})

    monkeypatch.setattr(app.llm.httpx, "post", post)
    monkeypatch.setattr(app.llm, "_desktop_server_alive", lambda: owned)
    pipeline = make_client(START_WORKER="false", LLM_PROVIDER="ollama", LLM_MODEL="sample",
                           OLLAMA_URL="http://127.0.0.1:11434").app.state.pipeline
    assert isinstance(pipeline.llm, OllamaClient)
    with pipeline.generation_context({"release_models": enabled}):
        if used:
            pipeline.llm.chat([{"role":"user", "content":"test"}])
    releases = [data for url, data in requests if url.endswith("/api/generate")]
    assert releases == ([{"model": "sample", "keep_alive": 0, "stream": False}] if owned and enabled and used else [])
    OllamaClient("https://remote.example", "external").release_owned_model()
    assert len(requests) == int(used) + len(releases)
