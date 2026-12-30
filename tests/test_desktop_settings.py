"""Desktop request boundaries, cross-window AI scheduling and idle model cleanup."""
import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import now
from app.llm import LLMError, OllamaClient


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
        response = local.post(path, json=batch)
        assert response.status_code == 200
        assert response.json() == {"changes": [], "skipped_ids": [100], "retry_count": 2}
        assert chat.call_count == 4
        chat.side_effect = LLMError("private diagnostic")
        assert local.post(path, json=batch).status_code == 503
        chat.side_effect = None
        chat.return_value = {"content": '{"changes":[]}'}
        assert local.post(path, json=batch).json() == {"changes": []}
        assert db.get_cues("job_edit") == []


def test_imported_subtitles_use_local_assistant_without_a_generation_job(make_client, monkeypatch):
    app = make_client(START_WORKER="false").app
    pipeline = app.state.pipeline
    change = {"id": 2, "text": "Good afternoon", "reason": "Formal greeting"}
    chat = Mock(return_value={"content": json.dumps({"changes": [change]})})
    monkeypatch.setattr(pipeline.llm, "chat", chat)
    batch = {"instruction": "Make the greeting formal", "version": "original",
             "lines": [{"id": 2, "text": "Hi", "source": "Hi", "editable": True}]}
    path = "/api/v1/editor/assistant"
    with TestClient(app, client=("192.0.2.1", 61000)) as remote:
        assert remote.post(path, json=batch).status_code == 403
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        assert local.post(path, json={**batch, "version": "translated"}).status_code == 422
        with pipeline.generation_context({}):
            assert local.post(path, json=batch).status_code == 409
        chat.assert_not_called()
        assert local.post(path, json=batch).json() == {"changes": [change]}
        chat.return_value = {"content": "invalid"}
        assert local.post(path, json=batch).json() == {
            "changes": [], "skipped_ids": [2], "retry_count": 2,
        }
        assert app.state.db.list_jobs() == []


@pytest.mark.parametrize("provider", ["ollama", "openai"])
def test_editor_recovers_from_bad_model_payloads_over_http(make_client, monkeypatch, provider):
    app = make_client(START_WORKER="false", LLM_PROVIDER=provider, LLM_MODEL="local-fixture").app
    app.state.db.create_job({
        "job_id": "fixture", "status": "done", "stage": "done", "percent": 100,
        "title": "Train", "target_language": "zh-Hant", "translation_made": 1,
        "spoken_language": "English", "created_at": now(), "updated_at": now(),
    })
    body = {
        "version": "original", "instruction": "Use the formal name",
        "lines": [{"id": i, "text": "Hi", "source": "Hi", "editable": True} for i in (20, 45)],
    }
    good = {"id": 45, "text": "Hello", "reason": "Greeting"}
    calls = []

    def post(url, **kwargs):
        payload = kwargs["json"]
        data = json.loads(payload["messages"][1]["content"])
        ids = [row["id"] for row in data["lines"] if row["editable"]]
        calls.append(ids)
        if provider == "ollama":
            assert payload["format"]["properties"]["changes"]["items"]["properties"]["id"]["enum"] == ids
        else:
            assert payload["response_format"] == {"type": "json_object"}
        if len(calls) == 1:
            content = json.dumps({"changes": [good, {"id": 20, "text": "Hi again"}]})
        elif len(calls) == 2:
            return httpx.Response(200, content=b"{")
        elif len(calls) == 3:
            content = '{"changes":[{"id":20'
        else:
            content = '{"changes":[]}'
        message = {"message": {"content": content}}
        return httpx.Response(200, json=message if provider == "ollama" else {"choices": [message]})

    monkeypatch.setattr(httpx, "post", post)
    path = "/api/v1/jobs/fixture/assistant"
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        result = local.post(path, json=body)
        assert result.status_code == 200
        assert result.json() == {"changes": [good], "skipped_ids": [20], "retry_count": 2}
        assert calls == [[20, 45], [20], [20]]
        assert local.post(path, json=body).json() == {"changes": []}
        assert app.state.db.get_cues("fixture") == []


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
