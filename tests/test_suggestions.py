import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.db import now
from app.llm import LLMError


URL = "/api/v1/jobs/job_sample/suggestion"
ITEM = {"cue_id": 7, "version": "translated", "text": "還趕得上光嗎？", "source_text": "ひかりには間に合う？"}


@pytest.fixture
def editor(make_client, monkeypatch):
    app = make_client(START_WORKER="false").app
    db = app.state.db
    db.create_job({
        "job_id": "job_sample", "status": "done", "stage": "done", "percent": 100,
        "spoken_language": "Japanese", "target_language": "zh-Hant", "translation_made": 1,
        "title": "Last Train Home", "created_at": now(), "updated_at": now(),
    })
    db.save_background("job_sample", {"lore": "Hikari is a train."})
    db.replace_cues("job_sample", [
        {"id": 2, "start": 0, "end": 1, "original_text": "電車", "translated_text": "列車"},
        {"id": 7, "start": 2, "end": 3, "original_text": "ひかり", "translated_text": "光"},
        {"id": 9, "start": 4, "end": 5, "original_text": "ホーム", "translated_text": "月台"},
    ])
    chat = Mock(return_value={"content": '{"text":"還趕得上光號嗎？","reason":"Train name.","start":999}'})
    monkeypatch.setattr(app.state.pipeline.llm, "chat", chat)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        yield client, db, chat


def test_suggest_uses_current_draft_and_context_without_overwriting_job(editor):
    client, db, chat = editor
    original = db.get_cues("job_sample")
    chat.assert_not_called()
    result = client.post(URL, json=ITEM)
    assert result.status_code == 200
    assert result.json() == {"text": "還趕得上光號嗎？", "reason": "Train name."}
    chat.assert_called_once()
    assert chat.call_args.kwargs == {"json_mode": True}
    context = json.loads(chat.call_args.args[0][-1]["content"])
    assert context["current_text"] == ITEM["text"]
    assert context["source_text"] == ITEM["source_text"]
    assert context["output_language"] == "Traditional Chinese"
    assert context["title"] == "Last Train Home"
    assert context["background"] == "Hikari is a train."
    assert [row["translation"] for row in context["neighbors"]] == ["列車", "月台"]
    assert db.get_cues("job_sample") == original
    assert not db.get_corrections("job_sample")


def test_suggest_original_without_translation(editor):
    client, db, chat = editor
    db.update_job("job_sample", translation_made=0)
    assert client.post(URL, json=ITEM).status_code == 404
    chat.return_value = {"content": '{"text":"ひかりには間に合う？","reason":"Keep as is."}'}
    result = client.post(URL, json={**ITEM, "version": "original", "text": ITEM["source_text"]})
    assert result.status_code == 200
    assert json.loads(chat.call_args.args[0][-1]["content"])["output_language"] == "Japanese"


def test_rejects_invalid_or_unavailable_requests_before_calling_model(editor):
    client, db, chat = editor
    with TestClient(client.app, client=("192.0.2.1", 50000)) as remote:
        assert remote.post(URL, json=ITEM).status_code == 403
    for invalid in ({"version": "other"}, {"cue_id": True}, {"text": "  "}, {"source_text": "x" * 513}):
        assert client.post(URL, json={**ITEM, **invalid}).status_code == 422
    assert client.post(URL.replace("job_sample", "unknown"), json=ITEM).status_code == 404
    assert client.post(URL, json={**ITEM, "cue_id": 1}).status_code == 404
    db.update_job("job_sample", status="running")
    assert client.post(URL, json=ITEM).status_code == 409
    chat.assert_not_called()


def test_invalid_model_responses_are_not_returned(editor):
    client, _, chat = editor
    for content in ("bad json", "[]", '{"text":1}', '{"text":"00:00:01.000 --> 00:00:03.000","reason":"ok"}'):
        chat.return_value = {"content": content}
        assert client.post(URL, json=ITEM).status_code == 502
    chat.side_effect = LLMError("private diagnostic")
    result = client.post(URL, json=ITEM)
    assert result.status_code == 503
    assert "private diagnostic" not in result.text
