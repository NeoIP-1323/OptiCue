"""Guard an independent interpretation without teaching the app any test answers."""

import json
from unittest.mock import Mock

import pytest

from app.lore_writer import attested_entries
from app.meaning_review import check_meaning
from app.segmentation import Policy


def cue(n):
    return dict(id=n, start=n * 2, end=n * 2 + 1.7, original_text="In 8 years.", text="8 年前")


def reply(field, item):
    return {"content": json.dumps({field: [dict(id=1, **item)]})}


def test_alternative_then_comparison_uses_the_source_first_and_keeps_timing():
    model = Mock()
    model.chat.side_effect = [
        reply("cues", dict(meaning="In the future", text="8 年後")),
        reply("decisions", dict(choice="B", reason="The event is in the future")),
    ]
    original = cue(1)
    changes, issues = check_meaning(model, [original], "zh-Hant", Policy())
    assert "8 年前" not in model.chat.call_args_list[0].args[0][1]["content"]
    assert len(changes) == 1 and issues == []
    assert original == dict(cue(1), text="8 年後")


@pytest.mark.parametrize("alternative", ["9 年後", "", "8 年後" * 20])
def test_bad_alternatives_never_replace_the_original(alternative):
    model = Mock()
    model.chat.return_value = reply("cues", dict(text=alternative))
    original = cue(1)
    changes, issues = check_meaning(model, [original], "zh-Hant", Policy())
    assert not changes and issues and model.chat.call_count == 1
    assert original == cue(1)


def test_missing_comparison_id_retains_the_current_result():
    model = Mock()
    model.chat.side_effect = [reply("cues", dict(text="8 年後")), {"content": '{"decisions":[]}'}]
    original = cue(1)
    changes, issues = check_meaning(model, [original], "zh-Hant", Policy())
    assert not changes and issues and original == cue(1)


def test_safe_translations_do_not_need_the_extra_pass():
    model = Mock()
    assert check_meaning(model, [dict(id=1, original_text="Hello.", text="你好")], "zh-Hant", Policy()) == (
        [],
        [],
    )
    model.chat.assert_not_called()


def test_no_credit_or_unrelated_names_in_section_fallback():
    page = {"text": "== Characters\nRina\nMarco\n== Actors\nReed\n== Terms\nPine Gate"}
    data = attested_entries([page], "Rina and Reed pass Pine Gate.")
    assert data == {"characters": ["Rina"], "terms": ["Pine Gate"]}


def test_character_label_match_requires_attestation_on_both_sides():
    page = {"text": "== 登場人物\n船長エミリー\n== キャスト\n医学博士ミサキ"}
    data = attested_entries([page], "エミリーに会ったよ。ミサキ先生にも。")
    assert data == {"characters": ["エミリー"], "terms": []}
