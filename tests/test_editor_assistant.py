import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.editor_assistant import AssistantRequest, assist_subtitles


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
def test_bad_proposal_invalidates_the_batch(changes):
    with pytest.raises(ValueError):
        assist_subtitles(model(changes), AssistantRequest(**ITEM), JOB, {})


@pytest.mark.parametrize("patch", [
    {"instruction": " "}, {"instruction": "a" * 1201}, {"lines": []},
    {"lines": ITEM["lines"][:1]}, {"lines": ITEM["lines"] * 2},
    {"lines": [{**ITEM["lines"][1], "id": i + 1} for i in range(9)]},
    {"lines": [{**ITEM["lines"][1], "editable": "true"}]},
])
def test_invalid_request_is_rejected_before_contacting_model(patch):
    with pytest.raises(ValidationError):
        AssistantRequest(**{**ITEM, **patch})
