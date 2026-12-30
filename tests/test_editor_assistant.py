import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.editor_assistant import AssistantRequest, assist_subtitles
from app.llm import LLMError, LLMReplyError, OllamaClient


JOB = {"title": "Harbour Lights", "spoken_language": "Japanese", "target_language": "zh-Hant"}
ITEM = {
    "version": "translated",
    "instruction": "Hikari is a train here. Use 光號.",
    "lines": [
        {"id": 3, "text": "趕快", "source": "急いで", "editable": False},
        {"id": 14, "text": "光", "source": "ひかり", "editable": True},
        {"id": 7, "text": "在月台", "source": "ホーム", "editable": True},
    ],
}
CHANGE = {"id": 14, "text": "光號", "reason": "Train name."}


def model(changes):
    return Mock(chat=Mock(return_value={"content": json.dumps({"changes": changes})}))


def test_assistant_edits_only_the_draft_with_user_context():
    llm = model([{**CHANGE, "start": 0.4}, {"id": 7, "text": "在月台", "reason": "No change."}])
    request = AssistantRequest(**ITEM)
    answer = assist_subtitles(llm, request, JOB, {"lore": "A train station."})
    assert answer == {"changes": [CHANGE]}
    assert request.model_dump() == ITEM
    llm.chat.assert_called_once()
    assert llm.chat.call_args.kwargs == {"json_mode": True}
    messages, = llm.chat.call_args.args
    data = json.loads(messages[1]["content"])
    assert data["lines"] == ITEM["lines"]
    assert data["instruction"] == ITEM["instruction"]
    assert data["output_language"] == "Traditional Chinese"
    assert data["background"] == "A train station."
    assert data["title"] == JOB["title"]


def test_assistant_can_leave_the_original_track_unchanged():
    llm = model([])
    request = AssistantRequest(**{**ITEM, "version": "original"})
    assert assist_subtitles(llm, request, JOB, {}) == {"changes": []}
    assert json.loads(llm.chat.call_args.args[0][1]["content"])["output_language"] == "Japanese"


@pytest.mark.parametrize("changes", [
    [CHANGE, CHANGE], [{**CHANGE, "id": 3}], [{**CHANGE, "id": True}],
    [{**CHANGE, "id": 5}], [{**CHANGE, "text": "00:01:01.000 --> 00:02:00.010"}],
    [{**CHANGE, "text": "first\n  \nsecond"}], [{**CHANGE, "text": " "}],
    [{**CHANGE, "text": "x" * 769}], [{**CHANGE, "reason": {}}], [None], {},
])
def test_bad_proposal_is_never_applied_or_retried_indefinitely(changes):
    llm = model(changes)
    item = AssistantRequest(**{**ITEM, "lines": ITEM["lines"][:2]})
    assert assist_subtitles(llm, item, JOB, {}) == {
        "changes": [], "skipped_ids": [14], "retry_count": 2,
    }
    assert llm.chat.call_count == 3


def _targets(call):
    data = json.loads(call.args[0][1]["content"])
    return [line["id"] for line in data["lines"] if line["editable"]]


def test_preserves_good_change_and_retries_only_the_duplicate_id(caplog):
    other = {"id": 7, "text": "在車站月台", "reason": "Station."}
    llm = model([CHANGE, other, {**other, "text": "different"}])
    answer = assist_subtitles(llm, AssistantRequest(**ITEM), JOB, {})
    assert answer == {"changes": [CHANGE], "retry_count": 2, "skipped_ids": [7]}
    assert [_targets(c) for c in llm.chat.call_args_list] == [[14, 7], [7], [7]]
    assert "duplicate_id" in caplog.text
    assert "光號" not in caplog.text and "在車站月台" not in caplog.text


def test_ollama_constrains_output_and_preserves_a_good_peer_during_recovery(monkeypatch):
    llm = OllamaClient("http://localhost", "any-model")
    other = {"id": 7, "text": "在車站月台", "reason": "Station."}
    chat = Mock(side_effect=[
        {"content": json.dumps({"changes": [CHANGE, {"id": 7, "text": "missing reason"}]})},
        {"content": json.dumps({"changes": [other]})},
    ])
    monkeypatch.setattr(llm, "chat", chat)
    answer = assist_subtitles(llm, AssistantRequest(**ITEM), JOB, {})
    assert answer == {"changes": [CHANGE, other], "retry_count": 1}
    for call, ids in zip(chat.call_args_list, [[14, 7], [7]], strict=True):
        assert _targets(call) == ids
        schema = call.kwargs["schema"]["properties"]["changes"]
        assert schema["maxItems"] == len(ids)
        assert schema["items"]["properties"]["id"]["enum"] == ids
        assert schema["items"]["required"] == ["id", "text", "reason"]


@pytest.mark.parametrize("failure,category", [
    ({"content": '{"changes":[{"id":14,"text":"private reply"'}, "invalid_json"),
    ({"content": '{"changes":null}'}, "invalid_changes_array"),
    ({"content": "x" * 16001}, "oversized_response"),
    ({"content": ""}, "empty_response"),
    ({"content": "[" * 1200 + "]" * 1199}, "invalid_json"),
    ({"content": r'{"changes":[{"id":14,"text":"\ud800","reason":"ok"}]}'}, "invalid_text"),
    (LLMReplyError("language model returned malformed JSON"), "incomplete_model_reply"),
    (LLMError("truncated output from provider"), "incomplete_model_reply"),
])
def test_isolated_reply_errors_retry_and_recover_without_leaking_content(failure, category, caplog):
    item = AssistantRequest(**{**ITEM, "lines": ITEM["lines"][:2]})
    llm = Mock(chat=Mock(side_effect=[failure, model([CHANGE]).chat.return_value]))
    assert assist_subtitles(llm, item, JOB, {}) == {"changes": [CHANGE], "retry_count": 1}
    assert category in caplog.text
    assert "private reply" not in caplog.text and ITEM["instruction"] not in caplog.text


def test_recovers_surrounding_lines_when_one_breaks_the_whole_reply():
    item = AssistantRequest(**{**ITEM, "lines": [
        {**ITEM["lines"][1], "id": i} for i in range(11, 19)
    ]})
    def chat(messages, **kwargs):
        ids = [line["id"] for line in json.loads(messages[1]["content"])["lines"] if line["editable"]]
        if 16 in ids:
            return {"content": '{"changes":['}
        return {"content": json.dumps({"changes": [{**CHANGE, "id": i} for i in reversed(ids)]})}
    llm = Mock(chat=Mock(side_effect=chat))
    result = assist_subtitles(llm, item, JOB, {})
    assert [entry["id"] for entry in result["changes"]] == [11, 12, 13, 14, 15, 17, 18]
    assert result["skipped_ids"] == [16]
    assert result["retry_count"] == 6
    assert [_targets(c) for c in llm.chat.call_args_list] == [
        list(range(11, 19)), [11, 12, 13, 14], [15, 16, 17, 18], [15], [16], [17], [18],
    ]


def test_outage_during_recovery_keeps_the_good_proposal_and_stops():
    llm = Mock(chat=Mock(side_effect=[
        model([CHANGE, {"id": 7}]).chat.return_value, LLMError("cannot reach language model"),
    ]))
    assert assist_subtitles(llm, AssistantRequest(**ITEM), JOB, {}) == {
        "changes": [CHANGE], "retry_count": 1, "skipped_ids": [7], "interrupted": True,
    }
    assert llm.chat.call_count == 2


def test_offline_model_does_not_fan_out():
    llm = Mock(chat=Mock(side_effect=LLMError("cannot reach language model")))
    with pytest.raises(LLMError):
        assist_subtitles(llm, AssistantRequest(**ITEM), JOB, {})
    llm.chat.assert_called_once()


@pytest.mark.parametrize("patch", [
    {"instruction": " "}, {"instruction": "a" * 1201}, {"lines": []},
    {"lines": ITEM["lines"][:1]}, {"lines": ITEM["lines"] * 2},
    {"lines": [{**ITEM["lines"][1], "id": i + 1} for i in range(9)]},
    {"lines": [{**ITEM["lines"][1], "editable": "true"}]},
])
def test_invalid_request_is_rejected_before_contacting_model(patch):
    with pytest.raises(ValidationError):
        AssistantRequest(**{**ITEM, **patch})
