"""Fictional work fixtures for bilingual credit and old cache recovery contracts."""

import json

import pytest

from app.honorifics import check_honorifics
from app.knowledge import KnowledgeStore
from app.linked_names import add_linked_names


TITLE = "Hidden Lanterns"
JA = "https://example.test/ja/lanterns"
ZH = "https://example.test/zh/lanterns"
BIO = "https://example.test/en/roles"


def pages():
    return [
        dict(language="ja", role="uploaded_title", title="ミラノー夜景", url=JA,
             text="MIRANΩ\n* 森川美帆 - 青山花\n森川 美帆（もりかわ みほ）"),
        dict(language="zh", role="uploaded_title", title="夜色", url=ZH,
             text="MIRANΩ - 夜色\nミラノ－夜景\n* 森川美穗 - 青山花"),
        dict(language="en", role="character_list", title="Cast", url=BIO,
             text="== Miho Morikawa ==\nMiho Morikawa (森川 美帆, Morikawa Miho) is a pilot. She flies at night."),
    ]


def references(editions):
    doc = dict(status="saved", source=JA, source_identity={"entity_id": "Q4242", "url": JA},
               source_language="ja", target_language="zh-Hant", related_sources=editions)
    add_linked_names(doc, editions, "ja", "zh-Hant")
    return doc


def test_credit_carries_its_role_reading_gender_and_target_spelling_through_cache(tmp_path):
    doc = references(pages())
    store = KnowledgeStore(tmp_path)
    store.save_title_lore(TITLE, None, "Fictional work", [], evidence=doc)
    saved = store.find_saved_title(TITLE)
    parts = {item["part"]: item for item in saved["translations"]["characters"]}
    assert {k: (p["source"], p["translated"], p["reading"]) for k, p in parts.items()} == {
        "full": ("森川美帆", "森川美穗", "morikawamiho"),
        "given": ("美帆", "美穗", "miho"),
        "family": ("森川", "森川", "morikawa"),
    }
    assert all(p["role_url"] == JA and p["reading_url"] in {JA, BIO} and
               p["evidence_url"] == ZH and p["credit"] == "森川美帆" for p in parts.values())
    assert saved["character_genders"] == [{"character": "森川美帆", "gender": "female", "stated_by": BIO}]
    cue = {"id": 1, "source_text": "森川さん", "text": "森川先生"}
    check_honorifics([cue], {"status": "saved", **saved}, "ja", "zh-Hant")
    assert cue["text"] == "森川小姐"


@pytest.mark.parametrize("issue", ["other actor", "two roles", "no reading", "conflicting reading",
                                   "different edition", "different form", "conflicting form"])
def test_unverified_or_ambiguous_actor_connections_cannot_supply_gender_or_names(issue):
    ja, zh, bio = pages()
    if issue == "other actor":
        zh["text"] = "* 森川美穗 - 山下明"
    elif issue == "two roles":
        ja["text"] += "\n* 秋山千春 - 青山花"
    elif issue == "no reading":
        ja["text"] = "* 森川美帆 - 青山花"
        bio["text"] = "No credits"
    elif issue == "conflicting reading":
        ja["text"] += "\n森川 美帆（もりかわ みか）"
    elif issue == "different edition":
        zh["role"] = "linked_series"
    elif issue == "different form":
        zh["text"] = "* 北田蘭 - 青山花"
    else:
        zh["text"] += "\n森川美保（森川美帆）（別名飾）"
    doc = references([ja, zh, bio])
    assert not doc.get("translations", {}).get("characters")
    assert not doc.get("character_genders")


def test_explicit_bilingual_credit_preserves_full_name_when_word_boundaries_differ():
    ja, zh, bio = pages()
    zh["text"] = "森川美穗子（森川美帆）（陳雲飾）"
    doc = references([ja, zh, bio])
    pair, = doc["translations"]["characters"]
    assert (pair["part"], pair["source"], pair["translated"]) == ("full", "森川美帆", "森川美穗子")


@pytest.mark.parametrize("issue", ["actor", "wrong heading", "wrong reading", "no pronoun", "conflict",
                                   "actor in lead", "secondary person", "speaker switch", "conflicting subjects", "object"])
def test_gender_must_come_from_the_credited_character_biography(issue):
    ja, zh, bio = pages()
    other = []
    if issue == "actor":
        bio["text"] = bio["text"].replace("She flies at night.", "She is portrayed by an actor.")
    elif issue == "wrong heading":
        bio["text"] = bio["text"].replace("== Miho", "== Sora")
    elif issue == "wrong reading":
        bio["text"] = bio["text"].replace("Morikawa Miho", "Morikawa Hana")
    elif issue == "no pronoun":
        bio["text"] = bio["text"].replace("She flies at night.", "")
    elif issue == "actor in lead":
        bio["text"] = bio["text"].replace("a pilot. She flies at night.", "played by a stunt pilot. He is an actor.")
    elif issue == "secondary person":
        bio["text"] = bio["text"].replace("a pilot. She flies at night.",
                                          "a pilot who works for a retired captain. The captain says he never sleeps.")
    elif issue == "speaker switch":
        bio["text"] = bio["text"].replace("She flies at night.", "The captain greets everyone. He boards a plane.")
    elif issue == "conflicting subjects":
        bio["text"] += " She lands. He flies back."
    elif issue == "object":
        bio["text"] = bio["text"].replace("a pilot. She flies at night.", "a pilot who works for him.")
    else:
        other.append({**bio, "url": BIO + "2", "text": bio["text"].replace("She", "He")})
    doc = references([ja, zh, bio, *other])
    assert not doc.get("character_genders")
    cue = {"id": 1, "source_text": "森川さん", "text": "森川先生"}
    records = check_honorifics([cue], doc, "ja", "zh-Hant")
    assert cue["text"] == "森川"
    assert any(r["kind"] == "grammar_flag" for r in records)


@pytest.mark.parametrize(("description", "gender"), [
    ("As a member of the night flight team, she monitors the weather.", "female"),
    ("His job is to fly every day.", "male"),
    ("She flies at night. The captain says he flies by day. He prefers the morning.", "female"),
])
def test_direct_biography_subject_survives_other_characters_in_the_paragraph(description, gender):
    ja, zh, bio = pages()
    bio["text"] = bio["text"].replace("She flies at night.", description)
    doc = references([ja, zh, bio])
    assert doc["character_genders"] == [{"character": "森川美帆", "gender": gender, "stated_by": BIO}]


@pytest.mark.parametrize("issue", [None, "spelling", "not printed", "two symbols", "other title",
                                   "different page", "not adjacent"])
def test_brand_needs_matching_parallel_headings_and_a_printed_stylized_word(issue):
    ja, zh, _ = pages()
    if issue == "spelling":
        zh["text"] = zh["text"].replace("MIRANΩ", "MIRINΩ")
    elif issue == "not printed":
        ja["text"] = "Some other trademark"
    elif issue == "two symbols":
        for page in (ja, zh):
            page["text"] = page["text"].replace("MIRANΩ", "MIRΔNΩ")
    elif issue == "other title":
        zh["text"] = zh["text"].replace("夜景", "遠景")
    elif issue == "different page":
        zh["role"] = "linked_series"
    elif issue == "not adjacent":
        zh["text"] = zh["text"].replace("\nミラノ", "\nunrelated heading\nミラノ")
    doc = references([ja, zh])
    terms = doc.get("translations", {}).get("terms", [])
    if issue is not None:
        assert terms == [] and not doc.get("target_spellings")
    else:
        assert terms == [dict(source="ミラノ", translated="MIRANΩ", role_url=JA, evidence_url=ZH)]
        assert doc["target_spellings"] == [dict(form="MIRANΩ", evidence_url=ZH)]


def test_legacy_title_moves_under_series_only_after_current_evidence_validates_each_name(tmp_path):
    store = KnowledgeStore(tmp_path)
    rows = [
        {"source": "美 帆", "translated": "美穗", "target_language": "zh-Hant", "evidence_url": "old-location"},
        {"source": "美保", "translated": "美穗", "target_language": "zh-Hant"},
        {"source": "森川", "translated": "森川", "target_language": "zh-Hant", "work_entity": "Q123"},
        {"source": "森川", "translated": "森川", "target_language": "zh-Hant", "source_language": "en"},
        {"source": "森川", "translated": "森川", "target_language": "zh-Hans"},
    ]
    legacy = store.title_path(TITLE)
    legacy.write_text(json.dumps({"title": TITLE, "names": rows}), encoding="utf8")
    doc = references(pages())
    store.save_title_lore(TITLE, "Night Series", "New information", [], evidence=doc)
    assert doc["research_metrics"]["revalidated_names"] == 1
    current = store.verified_names(TITLE, "Night Series", "ja", "zh-Hant")
    assert set(current) == {"美帆"}
    row = current["美帆"]
    assert row["work_entity"] == "Q4242" and row["evidence_url"] == ZH
    assert row["kind"] == "character name" and row["status"] == "verified"
    assert not store.verified_names(TITLE, "Night Series", "ja", "zh-Hans")
    assert not store.verified_names("Other film", "Night Series", "ja", "zh-Hant")
    assert store.find_saved_title(TITLE)["lore"] == "New information"
    assert json.loads(legacy.read_text(encoding="utf8"))["names"] == rows


@pytest.mark.parametrize("issue", ["wrong reading link", "wrong target link", "ambiguous", "new entity", "other spelling"])
def test_missing_or_conflicting_evidence_cannot_promote_unbound_legacy_aliases(tmp_path, issue):
    store = KnowledgeStore(tmp_path)
    doc = references(pages())
    pair = next(p for p in doc["translations"]["characters"] if p["part"] == "given")
    old_form = "美穗"
    if issue == "wrong reading link":
        pair["reading_url"] = "https://example.test/unrelated"
    elif issue == "wrong target link":
        pair["evidence_url"] = "https://example.test/unrelated"
    elif issue == "ambiguous":
        doc["translations"]["characters"].append({**pair, "translated": "雅美"})
    elif issue == "new entity":
        previous = references(pages())
        previous["source_identity"] = {"entity_id": "Q72", "url": JA}
        store.save_title_lore(TITLE, None, "Older setting", [], evidence=previous)
    else:
        old_form = "光子"
    store.save_name(TITLE, None, "美帆", old_form, "zh-Hant", "https://example.test/old", source_language="ja")
    store.save_title_lore(TITLE, None, "New information", [], evidence=doc)
    assert not store.verified_names(TITLE, None, "ja", "zh-Hant")


def test_same_title_different_series_cannot_return_a_shared_record(tmp_path):
    store = KnowledgeStore(tmp_path)
    store.save_title_lore(TITLE, TITLE, "First setting", [], evidence=references(pages()))
    assert store.find_saved_title(TITLE, TITLE)["lore"] == "First setting"
    assert not store.find_saved_title(TITLE, "Unrelated story").get("lore")


def test_different_series_with_identical_filename_keys_never_overwrite_one_another(tmp_path):
    store = KnowledgeStore(tmp_path)
    series_names = ("Series", "Series!", "Series?")
    for i, series in enumerate(series_names):
        doc = references(pages())
        doc["source_identity"]["entity_id"] = f"Q20{i}"
        store.save_title_lore(TITLE, series, f"Setting {i}", [], evidence=doc)
        store.save_name(TITLE, series, "星", f"別名{i}", "zh-Hant", ZH, source_language="ja")
    assert len({store.title_path(TITLE, series) for series in series_names}) == 3
    assert not store.find_saved_title(TITLE).get("lore")
    for i, series in enumerate(series_names):
        assert store.find_saved_title(TITLE, series)["lore"] == f"Setting {i}"
        row = store.verified_names(TITLE, series, "ja", "zh-Hant")["星"]
        assert (row["translated"], row["work_entity"]) == (f"別名{i}", f"Q20{i}")


def test_fresh_contradictory_credit_revokes_old_spelling_even_for_the_same_work(tmp_path):
    store = KnowledgeStore(tmp_path)
    doc = references(pages())
    store.save_title_lore(TITLE, None, "Earlier version", [], evidence=doc)
    store.save_name(TITLE, None, "美帆", "美保", "zh-Hant", ZH, source_language="ja")
    assert store.verified_names(TITLE, None, "ja", "zh-Hant")["美帆"]["translated"] == "美保"
    store.save_title_lore(TITLE, None, "Rechecked", [], evidence=references(pages()))
    available = store.verified_names(TITLE, None, "ja", "zh-Hant")
    assert "美帆" not in available or available["美帆"]["translated"] == "美穗"
