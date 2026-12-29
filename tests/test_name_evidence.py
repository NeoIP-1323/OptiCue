"""Work-specific spellings must have evidence in the selected work and the cue."""

import json
from unittest.mock import Mock

import pytest

from app.name_lookup import protect_verified_spans, resolve_names


SOURCE = "https://example.test/zh/story"
ENGLISH = "https://example.test/en/story"


def document():
    return {
        "title": "Sky Rain", "status": "saved", "source": SOURCE, "target_language": "zh-Hant",
        "source_identity": {"entity_id": "Q123", "url": SOURCE},
        "related_sources": [
            {"title": "Sky Rain", "url": ENGLISH, "language": "en", "role": "chosen_page"},
        ],
    }


def check(doc, lines, mentions, *, page="", english="", spoken="ja"):
    model, lookup = Mock(), Mock()
    lookup.collect_research_pages.return_value = [
        {"url": SOURCE, "title": "Sky Rain", "language": "zh", "text": page},
        {"url": ENGLISH, "title": "Sky Rain", "language": "en", "text": english},
    ]
    lookup.search.return_value = []
    model.chat.return_value = {"content": json.dumps({"items": mentions}, ensure_ascii=False)}
    cues = [{"id": i, "source_text": src, "text": tr} for i, (src, tr) in enumerate(lines, 1)]
    answer = resolve_names(model, lookup, None, cues, "Sky Rain", None, spoken, "zh-Hant", document=doc)
    return answer, model, lookup


def mention(cid, name, span, kind="character name", **extra):
    return {"cue_id": cid, "original_name": name, "translated_span": span, "kind": kind, **extra}


def test_cast_short_name_needs_both_written_and_phonetic_evidence_and_preserves_surroundings():
    doc = {**document(), "characters": ["田中美咲"]}
    lines = [
        ("美咲はどこ", "美咲在哪裡"),
        ("みさきちゃん", "美咲醬"),
        ("ミサキはどこ", "米莎在哪裡"),
        ("みさきちゃんに", "送給みさき"),
        ("みさきさん", "美咲小姐"),
    ]
    result, model, lookup = check(doc, lines, [mention(3, "ミサキ", "米莎")], page="田中美咲")
    assert result["texts"] == {1: "美咲在哪裡", 2: "美咲醬", 3: "美咲在哪裡", 4: "送給美咲", 5: "美咲小姐"}
    assert result["log"]["recovered_mentions"] == 4
    assert all(item["confirmed"] == "美咲" for item in result["log"]["confirmed"])
    assert model.chat.call_count == 1
    assert lookup.collect_research_pages.call_count == 1
    lookup.search.assert_not_called()
    after_review = [{"id": 3, "text": "米莎在哪兒"}]
    changes, unresolved = protect_verified_spans(after_review, result["log"]["confirmed"], result["texts"])
    assert len(changes) == 1 and not unresolved and after_review[0]["text"] == "美咲在哪兒"


@pytest.mark.parametrize("page,spoken_form", [
    ("田中美咲 佐藤美沙紀", "みさき"),
    ("佐藤花子", "みさき"),
    ("田中美咲", "みさこ"),
])
def test_homophones_missing_pages_and_near_sounds_do_not_create_aliases(page, spoken_form):
    doc = {**document(), "characters": ["田中美咲", "佐藤美沙紀"]}
    lines = [("美咲", "美咲"), (spoken_form, "美咲"), ("ミサキ", "米莎")]
    result, _, _ = check(doc, lines, [mention(3, "ミサキ", "米莎")], page=page)
    assert result["texts"][3] == "米莎"
    assert not result["log"]["replacements"]


@pytest.mark.parametrize("conflict", [False, True])
def test_linked_cast_reading_resolves_only_the_spoken_part_and_never_another_written_name(conflict):
    pair = {"source": "美咲", "translated": "美咲", "reading": "misaki",
            "evidence_url": SOURCE, "reading_url": ENGLISH}
    cast = [pair, {"source": "田中美咲", "translated": "田中美咲", "evidence_url": SOURCE}]
    if conflict:
        cast.append({**pair, "source": "美沙紀", "translated": "美沙紀"})
    doc = {**document(), "translations": {"characters": cast}}
    lines = [("田中美咲", "田中美咲"), ("みさきの友達", "美沙紀的朋友"), ("美沙紀", "美沙紀")]
    result, _, _ = check(doc, lines, [mention(2, "みさき", "美沙紀")])
    assert result["texts"][2] == ("美沙紀的朋友" if conflict else "美咲的朋友")
    assert result["texts"][3] == "美沙紀"
    assert [v["confirmed"] for v in result["log"]["confirmed"] if v["cue_id"] == 1] == ["田中美咲"]


def test_linked_reading_without_a_written_identity_is_not_enough():
    pair = {"source": "美咲", "translated": "美咲", "reading": "misaki",
            "evidence_url": SOURCE, "reading_url": ENGLISH}
    doc = {**document(), "translations": {"characters": [pair]}}
    result, _, _ = check(doc, [("ミサキ", "米莎")], [mention(1, "ミサキ", "米莎")])
    assert not result["log"]["confirmed"]


def test_matching_cast_readings_are_checked_locally_and_uncertain_mentions_stay_flagged():
    pair = {"source": "美咲", "translated": "美咲", "reading": "misaki",
            "evidence_url": SOURCE, "reading_url": ENGLISH}
    doc = {**document(), "translations": {"characters": [pair]}}
    lines = [("ミサキ", "美咲"), ("みさきちゃん", "美咲醬"), ("美沙紀", "美沙紀"), ("みさこちゃん", "美咲")]
    mentions = [mention(i, src, text) for i, (src, text) in enumerate(lines, 1)]
    result, model, lookup = check(doc, lines, mentions)
    assert [v["cue_id"] for v in result["log"]["confirmed"]] == [1, 2]
    assert [v["cue_id"] for v in result["log"]["unresolved"]] == [3, 4]
    assert not result["log"]["replacements"]
    assert model.chat.call_count == 1
    lookup.search.assert_not_called()


@pytest.mark.parametrize("problem", [None, "missing-role", "unlinked", "different-page", "ordinary"])
def test_bilingual_role_needs_linked_credits_and_matching_article_spelling(problem):
    pair = {"source": "フェニックス", "translated": "Phoenix", "evidence_url": SOURCE, "role_url": ENGLISH}
    if problem == "missing-role":
        pair.pop("role_url")
    elif problem == "unlinked":
        pair["role_url"] = "https://example.test/other"
    doc = {
        **document(),
        "translations": {"terms": [pair]},
        "target_spellings": [{"form": "Phoenix", "evidence_url": ENGLISH if problem == "different-page" else SOURCE}],
    }
    kind = "ordinary word" if problem == "ordinary" else "lore term"
    result, _, _ = check(doc, [("フェニックスだ", "這是菲尼克斯")], [mention(1, "フェニックス", "菲尼克斯", kind)])
    assert result["texts"][1] == ("這是Phoenix" if problem is None else "這是菲尼克斯")
    assert bool(result["log"]["confirmed"]) is (problem is None)


def test_verified_title_spelling_requires_a_matching_use_in_context_even_if_source_repeats():
    lines = [
        ("レインが来た", "Rain來了"),
        ("レーンと行こう", "和雷恩走吧"),
        ("レインが降る", "下雨了"),
        ("スカイ", "斯凱"),
    ]
    mentions = [
        mention(1, "レイン", "Rain", "lore term", title_spelling="Rain"),
        mention(2, "レーン", "雷恩", title_spelling="Rain"),
        mention(3, "レイン", "雨", "lore term"),
        mention(4, "スカイ", "斯凱", "lore term", title_spelling="Sky"),
    ]
    result, model, lookup = check(document(), lines, mentions)
    assert result["texts"] == {1: "Rain來了", 2: "和Rain走吧", 3: "下雨了", 4: "斯凱"}
    assert [item["evidence_url"] for item in result["log"]["replacements"]] == [ENGLISH]
    assert json.loads(model.chat.call_args.args[0][1]["content"])["title_spellings"] == ["Sky", "Rain"]
    assert model.chat.call_count == 1
    lookup.search.assert_not_called()


@pytest.mark.parametrize("target,english,correct", [
    ("守護者Rain", "Sky Rain (レイン, Rein)", True),
    ("守護者Rain", "Sky Rain", False),
    ("守護者", "Sky Rain (レイン, Rein)", False),
])
def test_recurring_alternates_need_pronunciation_and_target_evidence_even_after_an_aligned_use(
    target, english, correct
):
    lines = [("レイン", "Rain"), ("レーン", "雷恩斯"), ("レイン", "雷恩斯"),
             ("レイン", "下雨了"), ("レイン", "下雨了"), ("レイン", "雷伊恩")]
    mentions = [mention(i, src, text, "character name" if i in (2, 6) else "lore term")
                for i, (src, text) in enumerate(lines, 1)]
    result, _, _ = check(document(), lines, mentions, page=target, english=english)
    expected = "Rain" if correct else "雷恩斯"
    assert result["texts"] == {1: "Rain", 2: expected, 3: expected, 4: "下雨了", 5: "下雨了", 6: "雷伊恩"}


def test_glossary_links_are_scoped_to_kind_and_only_replace_unique_spans():
    pair = {"source": "Firefly", "aliases": ["Glowbug"], "translated": "飛螢", "evidence_url": SOURCE}
    doc = {**document(), "translations": {"terms": [pair]}}
    lines = [
        ("Launch Glowbug", "發射飛蟲"),
        ("Firefly", "飛蟲和飛蟲"),
        ("Firefly", "飛蟲和飛螢"),
        ("Firefly", "他是我們的飛蟲"),
        ("Firefly", "螢火蟲"),
    ]
    mentions = [mention(i, "Glowbug" if i == 1 else "Firefly", span, "lore term")
                for i, span in enumerate(["飛蟲", "飛蟲", "飛蟲", "他是我們的飛蟲"], 1)]
    result, model, _ = check(doc, lines, mentions, spoken="en")
    assert result["texts"] == {1: "發射飛螢", **{i: tr for i, (_, tr) in enumerate(lines, 1) if i != 1}}
    assert len(result["log"]["replacements"]) == 1
    assert model.chat.call_count == 1


@pytest.mark.parametrize("problem", ["ambiguous", "unlinked", "wrong-title", "wrong-target", "skipped"])
def test_unusable_glossary_links_are_not_confirmed(problem):
    pairs = [{"source": "Firefly", "translated": "飛螢", "evidence_url": SOURCE}]
    doc = {**document(), "translations": {"terms": pairs}}
    if problem == "ambiguous":
        pairs.append({**pairs[0], "translated": "星蟲"})
    elif problem == "unlinked":
        pairs[0]["evidence_url"] = "https://example.test/elsewhere"
    elif problem == "wrong-title":
        doc["title"] = "Some other work"
    elif problem == "wrong-target":
        doc["target_language"] = "de"
    elif problem == "skipped":
        doc["status"] = "skipped"
    result, _, _ = check(doc, [("Firefly", "飛蟲")], [mention(1, "Firefly", "飛蟲", "lore term")], spoken="en")
    assert result["texts"] == {1: "飛蟲"}
    assert not result["log"]["confirmed"]
