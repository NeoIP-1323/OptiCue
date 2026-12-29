"""Safety and accuracy contracts for linked names, Chinese address and review."""
import json
from unittest.mock import Mock

import pytest

from app.grammar import GrammarChecker
from app.honorifics import check_honorifics
from app.name_lookup import resolve_names
from app.support_apply import support_view
from app.translate import Translator


ZH, JA = "https://example.test/zh", "https://example.test/ja"


def cast(family="田中", given="美咲", reading="misaki"):
    return [
        {"credit": family + given, "part": part, "source": value, "translated": value,
         "evidence_url": ZH, "reading_url": JA, "reading": sound}
        for part, value, sound in [("full", family + given, None), ("family", family, None),
                                   ("given", given, reading)]
    ]


def document(*, pairs=(), gender="female"):
    return {
        "title": "New River", "status": "saved", "source": ZH, "target_language": "zh-Hant",
        "source_identity": {"entity_id": "Q12", "url": ZH}, "characters": ["田中 美咲"],
        "character_genders": [{"character": "田中 美咲", "gender": gender, "stated_by": "source text"}],
        "translations": {"characters": list(pairs)},
        "related_sources": [{"url": JA, "language": "ja", "role": "chosen_page"}],
    }


def verify(doc, rows):
    model, lookup = Mock(), Mock()
    lookup.collect_research_pages.return_value = []
    lookup.search.return_value = []
    mentions = [dict(cue_id=i, original_name=name, translated_span=span, **extra)
                for i, (_, _, name, span, extra) in enumerate(rows, 1)]
    model.chat.return_value = {"content": json.dumps({"items": mentions}, ensure_ascii=False)}
    cues = [dict(id=i, source_text=r[0], text=r[1]) for i, r in enumerate(rows, 1)]
    return resolve_names(model, lookup, None, cues, "New River", None, "ja", "zh-Hant", document=doc)


@pytest.mark.parametrize("gender,source,translated,expected", [
    ("female", "田中さん。", "啊，田中先生", "啊，田中小姐"),
    ("male", "田中さん!", "田中小姐請進", "田中先生請進"),
    ("unknown", "田中さん", "田中先生", "田中"),
    ("non-binary", "田中さん", "田中女士", "田中"),
    ("female", "田中さん", "田中女士", "田中女士"),
    ("female", "田中先生", "田中先生", "田中先生"),
    ("female", "田中さんと先生", "田中和先生", "田中和先生"),
    ("female", "田中さんと橋本さん", "田中先生和橋本小姐", "田中先生和橋本小姐"),
])
def test_gendered_titles_are_checked_independently_of_name_verification(gender, source, translated, expected):
    cue = dict(id=1, text=translated, corrected_text=source)
    logs = check_honorifics([cue], document(gender=gender), "Japanese", "zh-Hant")
    assert cue == dict(id=1, text=expected, corrected_text=source)
    assert bool([r for r in logs if r["kind"] == "grammar_change"]) == (expected != translated)
    if gender in {"unknown", "non-binary"} or source.count("さん") > 1:
        assert any(r["kind"] == "grammar_flag" and r["cue_id"] == 1 for r in logs)


def test_shared_surname_or_missing_research_never_establish_gender():
    doc = document()
    doc["character_genders"].append({"character": "田中 春樹", "gender": "male"})
    for record in [doc, None, {"status": "skipped"}, {**document(), "status": "skipped"}]:
        cue = dict(id=1, text="田中先生", corrected_text="田中さん。")
        logs = check_honorifics([cue], record, "Japanese", "zh-Hans")
        assert cue["text"] == "田中" and logs[-1]["kind"] == "grammar_flag"
    for spoken, target in [("en", "zh-Hant"), ("ja", "en")]:
        cue = dict(id=1, text="田中先生", corrected_text="田中さん。")
        assert not check_honorifics([cue], doc, spoken, target)
        assert cue["text"] == "田中先生"


def test_translation_and_both_review_prompts_explain_neutral_address():
    model = Mock()
    model.chat.return_value = {"content": json.dumps({"cues": [{"id": 1, "text": "田中小姐"}]})}
    cue = dict(id=1, start=1, end=3, text="田中さん")
    params = dict(spoken_language="Japanese", target_language="zh-Hant")
    doc = document()
    Translator(model).translate([cue], doc, **params)
    reviewer = GrammarChecker(model)
    translated = {**cue, "source_text": cue["text"], "text": "田中小姐"}
    reviewer.review_finished([translated], doc, **params)
    reviewer.check([translated], doc, **params)
    assert model.chat.call_count == 3
    for call in model.chat.call_args_list:
        system = call.args[0][0]["content"]
        assert all(word in system for word in ("さん", "先生", "小姐", "neutral"))
    for call in model.chat.call_args_list[1:]:
        system = call.args[0][0]["content"]
        assert "descriptors adjacent to a brand" in system and "given name or family name alone" in system


@pytest.mark.parametrize("stage", ["review_finished", "check"])
@pytest.mark.parametrize("source,short", [
    ("あ、 ミサキさん!", "美咲小姐"),
    ("あ、 ミサ紀さん!", "美咲小姐"),
    ("田中さん!", "田中小姐"),
    ("美咲", "美咲"),
])
def test_review_keeps_only_the_spoken_part_of_a_linked_name(stage, source, short):
    pairs = cast()
    pairs[0]["reading"], pairs[1]["reading"] = "tanakamisaki", "tanaka"
    model = Mock()
    proposed = "田中美咲" + ("小姐" if short.endswith("小姐") else "")
    model.chat.return_value = {"content": json.dumps({"cues": [{
        "id": 1, "text": proposed, "changes": [{"original": short, "corrected": proposed}]
    }]})}
    cue = dict(id=1, start=1, end=3, text=short, source_text=source)
    result = getattr(GrammarChecker(model), stage)(
        [cue], document(pairs=pairs), spoken_language="ja", target_language="zh-Hant",
    )
    assert result["texts"] == {1: short}
    assert all(row["kind"] == "grammar_flag" for row in result["records"])
    if stage == "review_finished":
        assert result["records"][0]["support_entry"] == "田中美咲"


@pytest.mark.parametrize("source", ["田中 美咲さん", "田中 ミサキさん"])
def test_full_review_can_restore_an_actually_spoken_full_name(source):
    pairs = cast()
    pairs[0]["reading"] = "tanakamisaki"
    model = Mock()
    model.chat.return_value = {"content": json.dumps({"cues": [{"id": 1, "text": "田中美咲小姐"}]})}
    cue = dict(id=1, start=1, end=3, text="美咲小姐", source_text=source)
    result = GrammarChecker(model).review_finished(
        [cue], document(pairs=pairs), spoken_language="ja", target_language="zh-Hant",
    )
    assert result["texts"] == {1: "田中美咲小姐"}


@pytest.mark.parametrize("risk", [None, "missing-anchor", "unlinked", "different-sound", "conflict", "ordinary"])
def test_homophone_requires_unique_credit_and_separate_family_evidence(risk):
    rows = cast()
    if risk == "conflict":
        rows.extend(cast("木下", "美沙希"))
    if risk == "unlinked":
        rows[2]["reading_url"] = "https://example.test/other"
    doc = document(pairs=rows)
    source = "春樹" if risk == "different-sound" else "美沙紀"
    kind = {"kind": "ordinary word" if risk == "ordinary" else "character name"}
    cues = [(source + "の話", source + "的事", source, source, kind)]
    if risk != "missing-anchor":
        cues.append(("田中さん", "田中小姐", "田中", "田中", {"kind": "character name"}))
    answer = verify(doc, cues)
    expected = source if risk else "美咲"
    assert answer["texts"][1] == expected + "的事"
    assert bool(answer["log"]["replacements"]) == (risk is None)


def test_compound_uses_only_a_verified_root_and_preserves_translated_descriptor():
    doc = document()
    doc["target_spellings"] = [{"form": "Sora", "evidence_url": ZH}]
    rows = [
        ("ホテルソラナが", "Sorana 旅館", "ホテルソラナ", "Sorana 旅館", {"kind": "lore term"}),
        ("ホテルソーラが", "Sora 旅館", "ホテルソーラ", "Sora 旅館", {"kind": "lore term"}),
        ("ソーラだ", "這是索拉", "ソーラ", "索拉", {"kind": "lore term", "title_spelling": "Sora"}),
        ("ソーラ", "天氣很好", "ソーラ", "天氣很好", {"kind": "ordinary word"}),
    ]
    result = verify(doc, rows)
    assert result["texts"] == {1: "Sorana 旅館", 2: "Sora 旅館", 3: "這是Sora", 4: "天氣很好"}
    assert [r["confirmed"] for r in result["log"]["confirmed"]] == ["Sora", "Sora"]
    assert result["log"]["confirmed"][0]["source_name"] == "ソーラ"
    assert verify(doc, rows[2:])["texts"][1] == "這是索拉"
    doc["target_spellings"][0]["evidence_url"] = "https://example.test/other"
    assert verify(doc, rows)["texts"][3] == "這是索拉"


def test_full_linked_credit_and_reading_must_agree_with_final_form_of_address():
    pairs = cast()
    doc = document(pairs=pairs)
    doc["character_genders"][0]["character"] = "田中美咲"
    doc["character_genders"].insert(0, {"character": "田中 美咲", "gender": "unknown"})
    assert {entry["gender"] for entry in support_view(doc)["entries"]} == {"female"}
    cues = [dict(id=1, corrected_text="ミサキさん", text="美咲先生"),
            dict(id=2, corrected_text="田中さん", text="田中先生"),
            dict(id=3, corrected_text="ミサキさん", text="春樹先生")]
    records = check_honorifics(cues, doc, "ja", "zh-Hant")
    assert [c["text"] for c in cues] == ["美咲小姐", "田中小姐", "春樹先生"]
    assert [(r["cue_id"], r["kind"]) for r in records] == [
        (1, "grammar_change"), (2, "grammar_change"), (3, "grammar_flag")
    ]


def test_linked_role_beats_a_title_guess_but_keeps_the_business_description():
    doc = document()
    doc["target_spellings"] = [{"form": label, "evidence_url": ZH} for label in ["Sora", "SoraΩ"]]
    doc["translations"]["terms"] = [{
        "source": "ソーラ", "translated": "SoraΩ", "evidence_url": ZH, "role_url": JA,
    }]
    rows = [
        ("ホテルソーラが", "Sora 旅館", "ホテルソーラ", "Sora 旅館", {"kind": "lore term"}),
        ("ソーラへ", "前往索拉", "ソーラ", "索拉", {"kind": "lore term"}),
    ]
    result = verify(doc, rows)
    assert result["texts"] == {1: "SoraΩ 旅館", 2: "前往SoraΩ"}


def test_mixed_script_full_name_requires_both_a_matching_reading_and_a_written_anchor():
    doc = document(pairs=[
        dict(credit="青木みさき", part="full", source="青木みさき", translated="青木美咲",
             evidence_url=ZH, reading_url=JA, reading="aokimisaki")
    ])
    rows = [
        ("青木美沙紀", "美沙紀", "青木美沙紀", "美沙紀", {"kind": "character name"}),
        ("青木美沙紀", "青木美沙紀", "青木美沙紀", "青木美沙紀", {"kind": "character name"}),
    ]
    result = verify(doc, rows)
    assert result["texts"] == {1: "美沙紀", 2: "青木美咲"}


def test_verified_brand_within_a_loanword_phrase_keeps_only_the_researched_part():
    from app.support_apply import compound_guidance

    evidence = dict(role_url="one", evidence_url="two")
    row = dict(source="ラベンダー", translated="LAVENDER", **evidence)
    doc = {"status": "saved", "translations": {"terms": [row]}}
    for source in ("カフェラベンダーの", "ラベンダーカフェに"):
        assert compound_guidance(doc, source, "zh-Hant") == [
            dict(verified_source="ラベンダー", keep="LAVENDER", translate_into_chinese="カフェ")
        ]
        assert not compound_guidance(doc, source, "en")
    doc["translations"]["terms"].append(dict(source="ラベンダーカフェ", translated="Lavender Cafe", **evidence))
    assert not compound_guidance(doc, "ラベンダーカフェに", "zh-Hans")
