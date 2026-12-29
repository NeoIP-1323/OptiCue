"""Local regressions for the first research turn, the provider boundary and linked evidence."""
import json
from unittest.mock import Mock

import pytest

from app.agent import ResearchAgent
from app.llm import LLMError
from app.titles import selected_title, title_from_filename, title_queries


def call(name, **args):
    return {"tool_calls": [{"name": name, "arguments": args}]}


def candidate(title="The Glass Lake", qid="Q10", **metadata):
    return {"id": "wikidata:" + qid, "url": "https://www.wikidata.org/wiki/" + qid,
            "entity_id": qid, "title": title, "description": "1994 film", **metadata}


def lookup_for(*items):
    provider = Mock(spec=["search", "fetch"])
    provider.search.return_value = list(items)
    provider.fetch.side_effect = lambda ref, lang: {
        **next(item for item in items if item["id"] == ref), "text": "Ada lives here.", "characters": ["Ada"],
    }
    return provider


def run(raw, provider, *actions):
    llm = Mock()
    llm.chat.side_effect = actions
    result = ResearchAgent(llm, provider, Mock()).run("job", raw, "Private dialogue", "zh-Hant", True, "Japanese")
    assert llm.chat.call_count <= 6
    return result["document"], result["log"]


@pytest.mark.parametrize("ending", [
    " long errors 02m08-05m35", " - short clip (02:08–05:35)", " [00:02:08 - 00:05:35] [1080P]",
    " 片段 00h02m08s-00h05m35s", "_sample_02m08s-05m35s", " 02:08.05 to 05:35.25",
])
def test_clean_clip_keeps_full_title_and_year(ending):
    work = "A River: Second Winter (1994)"
    raw = title_from_filename(work + ending + ".mp4")
    assert title_queries(raw) == [work, "A River: Second Winter"]


def test_model_supplies_first_search_before_network_without_dialogue():
    raw = "The Glass Lake international trailer"
    item = candidate()
    provider = lookup_for(item)
    llm = Mock()
    actions = iter([call("fetch_source", page=item["id"]), call("save_background_document", source=item["id"])])

    def chat(messages, *, tools):
        if not provider.search.called:
            assert [tool["function"]["name"] for tool in tools] == ["search_title"]
            assert json.loads(messages[1]["content"])["title"] == raw
            assert "Private dialogue" not in str(messages)
            return call("search_title", title="The Glass Lake", content_type="film")
        return next(actions)

    llm.chat.side_effect = chat
    result = ResearchAgent(llm, provider, Mock()).run("job", raw, "Private dialogue", "none", False)
    provider.search.assert_called_once_with("The Glass Lake", "film")
    assert result["document"]["display_title"] == raw
    assert result["document"]["research_title"] == "The Glass Lake"
    assert result["document"]["research_metrics"]["title_selection"] == "model"
    assert result["document"]["status"] == "saved"
    assert result["log"]["tool_calls"][0]["tool"] == "search_title"


def test_local_cleanup_when_model_unavailable_or_invents_a_title():
    raw = "The Glass Lake short clip 01m22-04m43"
    for first in [LLMError("unavailable"), call("search_title", title="Other Movie"),
                  call("search_title", title="https://other.invalid/title"), {"content": "not a tool"}]:
        provider = lookup_for()
        doc, log = run(raw, provider, first, call("skip_research", reason="no match"))
        provider.search.assert_called_once_with("The Glass Lake")
        assert doc["research_title"] == "The Glass Lake"
        assert doc["research_metrics"]["title_selection"] == "local"
        assert "Other Movie" not in str(log) and "other.invalid" not in str(log)


def test_bad_model_content_type_retries_without_filter_before_giving_up():
    item = candidate()
    provider = lookup_for(item)
    provider.search.side_effect = [[], [item]]
    doc, _ = run("The Glass Lake", provider, call("search_title", title=item["title"], content_type="series"),
                 call("fetch_source", page=item["id"]), call("save_background_document", source=item["id"]))
    assert doc["status"] == "saved"
    assert [c.args for c in provider.search.call_args_list] == [(item["title"], "series"), (item["title"],)]


def test_clean_variant_from_second_search_becomes_the_work_title():
    item = candidate("Sky: Night Bloom")
    provider = lookup_for(item)
    provider.search.side_effect = [[], [item]]
    raw = "Sky The Movie Night Bloom"
    doc, _ = run(raw, provider, call("search_title", title=raw), call("fetch_source", page=item["id"]),
                 call("save_background_document", source=item["id"]))
    assert doc["research_title"] == item["title"]
    assert doc["title_variants"] == [raw, item["title"]]


def test_model_cannot_erase_year_constraint_or_replace_work_with_a_franchise():
    year = "The Glass Lake (1994)"
    original = candidate()
    provider = lookup_for(candidate(qid="Q11", description="2019 film"), original)
    doc, _ = run(year, provider, call("search_title", title="The Glass Lake"),
                 call("fetch_source", page=original["id"]), call("save_background_document", source=original["id"]))
    assert doc["research_title"] == year and doc["source"] == original["url"]
    for suffix in [" II international trailer", " 2 clip", " S04E01", ": Three Dragons trailer", " (2022) teaser"]:
        assert selected_title("The Glass Lake", title_queries("The Glass Lake" + suffix)) is None
    assert title_queries("A Comedy of Errors") == ["A Comedy of Errors"]


@pytest.mark.parametrize("title,fragment", [
    ("A Comedy of Errors", "A Comedy of"), ("The Long Test", "The"), ("A Handful of Clips", "A Handful of"),
])
def test_clip_cleanup_does_not_truncate_a_real_title(title, fragment):
    queries = title_queries(title + " 00:11-02:19")
    assert queries == [title]
    assert selected_title(fragment, queries) is None
    assert "Final Test" in title_queries("Final Test 00:11-02:19")


def test_model_selected_release_year_is_retained_for_bare_search_and_cache():
    title = "The Glass Lake (1994)"
    original = candidate()
    remake = candidate(qid="Q11", description="2019 film")
    provider = lookup_for(original, remake)
    provider.search.side_effect = [[], [remake, original]]
    doc, _ = run(title + " final trailer", provider, call("search_title", title=title),
                 call("fetch_source", page=remake["id"]), call("fetch_source", page=original["id"]),
                 call("save_background_document", source=original["id"]))
    assert [c.args[0] for c in provider.search.call_args_list] == [title, "The Glass Lake"]
    assert doc["research_title"] == title and doc["source"] == original["url"]
    provider.fetch.assert_called_once_with(original["id"], "zh-Hant")


@pytest.mark.parametrize("title", [r"C:\private\Secret Folder\The Glass Lake.mkv", "https://private.invalid/movie",
                                   "../private/film", "The Glass Lake\nanother query", "clip 01m10-02m20"])
def test_no_path_or_unsafe_input_reaches_model_or_provider(title):
    provider = lookup_for()
    doc, _ = run(title, provider)
    provider.search.assert_not_called()
    assert doc["status"] == "skipped"


def test_verified_work_can_supply_its_series_and_character_list_separately(monkeypatch):
    film = candidate(series="Lake Tales")
    series = candidate("Lake Tales", "Q11", series="Lake Tales", role="series")
    unrelated = candidate("Other Film", "Q12", series="Other Film", role="series")
    roster = {"id": "wiki:List of Lake Tales characters", "title": "List of Lake Tales characters",
              "url": "https://en.wikipedia.org/wiki/List_of_Lake_Tales_characters",
              "series": "Lake Tales", "role": "character_list"}
    provider = lookup_for(film, series, unrelated, roster)
    provider.collect_research_pages = Mock(side_effect=[
        [{"url": "film-ja", "language": "ja", "role": "chosen_page", "text": "Ada"}],
        [{"url": "linked-en", "language": "en", "role": "chosen_page", "text": "Ada"}],
        [{"url": "roster-en", "language": "en", "role": "chosen_page", "text": "Ada"}],
    ])
    names = Mock()
    monkeypatch.setattr("app.linked_names.add_linked_names", names)
    writer = Mock(return_value=None)
    monkeypatch.setattr("app.lore_writer.write_lore", writer)
    doc, _ = run(film["title"], provider, call("search_title", title=film["title"]),
                 call("fetch_source", page=film["id"]), call("save_background_document", source=film["id"]))
    assert [c.args[0] for c in provider.collect_research_pages.call_args_list] == [film["id"], series["id"], roster["id"]]
    assert [p["role"] for p in names.call_args.args[1]] == ["chosen_page", "linked_series", "character_list"]
    assert all(p["role"] != "character_list" for p in writer.call_args.args[3])
    assert doc["source_identity"]["entity_id"] == "Q10"


@pytest.mark.parametrize("page_id,source_url,expected", [
    ("Q10", "film-ja", "Q10"), ("Q99", "film-ja", None), ("Q10", "unrelated-ja", None),
])
def test_film_identity_survives_series_selection_only_when_film_and_citation_agree(
    monkeypatch, page_id, source_url, expected
):
    film = candidate(series="Lake Tales")
    series = candidate("Lake Tales", "Q11", series="Lake Tales", role="series")
    provider = lookup_for(film, series)
    provider.collect_research_pages = Mock(return_value=[
        {"url": "film-ja", "language": "ja", "role": "uploaded_title", "text": "Ada", "entity_id": page_id},
        {"url": "series-ja", "language": "ja", "role": "chosen_page", "text": "Ada"},
    ])
    writer = Mock(return_value={
        "job_id": "job", "title": film["title"], "source": source_url, "status": "saved",
        "related_sources": [{"url": "film-ja", "role": "uploaded_title", "language": "ja"}],
        "characters": ["Ada"],
        "terms": [], "places": [], "translations": {},
    })
    monkeypatch.setattr("app.lore_writer.write_lore", writer)
    doc, _ = run(film["title"], provider, call("search_title", title=film["title"]),
                 call("fetch_source", page=series["id"]), call("save_background_document", source=series["id"]))
    assert writer.called and provider.collect_research_pages.call_args_list[0].args[0] == series["id"]
    assert doc["source_identity"].get("entity_id") == expected
