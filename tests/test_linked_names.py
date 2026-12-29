from types import SimpleNamespace

from app.knowledge import KnowledgeStore
from app.linked_names import add_linked_names, spoken_name_forms
from app.pipeline import Pipeline
from app.support_apply import support_view, window_support


def page(language, text, role="chosen_page"):
    return dict(language=language, text=text, title="Orbit Light", role=role,
                url=f"https://{language}.wikipedia.org/wiki/Orbit")


def editions():
    return [
        page("ja", "星野美咲 / 星組ミラージュ、星組コメット、星組サニー、森川花音"),
        page("en", "* Misaki Hoshino (星野 美咲, Hoshino Misaki): Actor\n"
                   "* Kanon Morikawa (森川 花音, Morikawa Kanon): Actor\n"),
        page("zh", "星野美咲（井田明 飾）\n星團Mirage的駕駛員。\n森川花音\n"
                   "佐藤葵（森田光 飾）\n星團Comet的駕駛員。\n井上明（石山彩 飾）\n星團Sunny的駕駛員。\n"
                   "星團Comet （星組コメット，Comet）\n星團Sunny （星組サニー，Sunny）"),
    ]


def test_bilingual_credit_alignment_stays_in_its_work():
    pages = editions()
    doc = {"status": "saved", "characters": []}
    add_linked_names(doc, pages, "Japanese", "zh-Hant")
    result = doc["translations"]["characters"]
    names = {p["source"]: p for p in result}
    assert names["美咲"]["reading"] == "misaki"
    assert names["美咲"]["evidence_url"] == pages[2]["url"]
    assert names["美咲"]["reading_url"] == pages[1]["url"]
    terms = {p["source"]: p for p in doc["translations"]["terms"]}
    assert terms["ミラージュ"]["translated"] == "Mirage"
    assert terms["ミラージュ"]["role_url"] == pages[0]["url"]
    context = window_support(support_view(doc), [{"text": "みさきちゃん"}])
    assert any(x.get("translated") == "美咲" for x in context["entries"])
    assert "target_spellings" not in context
    assert "Mirage" in window_support(support_view(doc), [{"text": "ミラージュ"}])["target_spellings"]


def test_wrong_edition_missing_credits_or_inconsistent_readings_are_ignored():
    pages = editions()
    pages[1]["role"] = "uploaded_title"
    doc = {}
    add_linked_names(doc, pages, "ja", "zh-Hans")
    assert not doc
    pages = editions()
    pages[1]["text"] = pages[1]["text"].replace("Hoshino Misaki", "Hoshino Miki")
    pages[2]["text"] = pages[2]["text"].replace("森川花音", "森川京子")
    add_linked_names(doc, pages, "ja", "zh-Hans")
    assert not doc["translations"].get("characters")
    assert not any(p["translated"] == "Mirage" for p in doc["translations"]["terms"])
    ignored = {}
    add_linked_names(ignored, editions(), "en", "zh-Hant")
    add_linked_names(ignored, editions(), "ja", "fr")
    assert not ignored


def test_measured_kana_name_is_protected_only_with_a_unique_credit_and_address():
    from app.cues import build_cues

    doc = {}
    add_linked_names(doc, editions(), "ja", "zh-Hant")
    tokens = ["ありがとう", "み", "さ", "き", "さん", "おはよう"]
    starts = [0, 1, 1.98, 2.1, 2.2, 2.5]
    words = [dict(text=t, start=s, end=s + 0.1) for t, s in zip(tokens, starts)]
    names = spoken_name_forms(doc, words)
    assert names == ["みさき", "みさきさん"]
    assert any("みさきさん" in c["text"] for c in build_cues(words, protected_names=names, pause_seconds=0.7))
    assert spoken_name_forms(doc, words[:4]) == []
    doc["translations"]["characters"].append(dict(source="美沙希", reading="misaki", reading_url="a", evidence_url="b"))
    assert spoken_name_forms(doc, words) == []


def test_cache_preserves_evidence_and_does_not_transfer_it_between_language_pairs(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge")
    pages = editions()
    doc = {"source_identity": {"entity_id": "Q777"}, "source": pages[0]["url"],
           "related_sources": pages, "target_language": "zh-Hant", "source_language": "ja"}
    add_linked_names(doc, pages, "ja", "zh-Hant")
    store.save_title_lore("Orbit Light", None, "A fictional drama", [], characters=["星野美咲"], evidence=doc)
    pipeline = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path),
                               db=SimpleNamespace(get_job=lambda _: {"spoken_language": "Japanese"}))
    job = {"title": "Orbit Light", "job_id": "sample", "target_language": "zh-Hant"}
    cached = Pipeline._saved_lore_document(pipeline, job, [{"text": "みさきさん"}])
    for key in ("related_sources", "target_spellings"):
        assert cached[key] == doc[key]
    assert cached["translations"] == {**doc["translations"], "places": []}
    assert Pipeline._saved_lore_document(pipeline, {**job, "target_language": "en"}, []) is None
