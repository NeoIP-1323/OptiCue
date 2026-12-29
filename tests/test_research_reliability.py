"""Offline exercises of the research controller, including failed and ambiguous lookups."""

import json
from unittest.mock import Mock

import pytest

from app.agent import ResearchAgent, _tool_message
from app.background_writer import _split_long, estimate_tokens
from app.llm import LLMError
from app.lookup import LookupError, WikipediaLookup
from app.lore_writer import write_lore
from app.titles import title_from_filename, title_queries


def result(title="Sea of Stars", tag="1", description="animated film"):
    return {
        "id": "wiki:" + tag,
        "title": title,
        "description": description,
        "url": "https://en.wikipedia.org/wiki/" + tag,
    }


def source(candidate):
    return {**candidate, "text": "Mira crosses the sea.", "characters": ["Mira"], "terms": [], "places": []}


class Lookup:
    def __init__(self, candidates):
        self.search = Mock(return_value=candidates)
        self.fetch = Mock(side_effect=lambda ref, lang: source(next(c for c in candidates if c["id"] == ref)))


def action(tool, **args):
    return {"tool_calls": [{"name": tool, "arguments": args}]}


def run(lookup, choices, *, title="Sea of Stars", length=1, limit=6):
    db = Mock()
    llm = Mock()
    llm.chat.side_effect = choices
    out = ResearchAgent(llm, lookup, db, limit).run(
        "job_test", title, "Mira sails.", "none", False, dialogue="Mira sails.\n" * length
    )
    assert db.save_background.call_args.args[1] == out["document"]
    assert llm.chat.call_count <= limit
    return out["document"], out["log"]


def test_release_metadata_does_not_erase_bracketed_titles():
    assert (
        title_from_filename("[Group-Raws][風 ～星际骑士传～][1080P][BDRip][HEVC-10bit][FLAC].mkv")
        == "風 ~星际骑士传~"
    )
    assert title_from_filename("Film Title [2024] [2160p] [x265].mov") == "Film Title [2024]"
    assert title_from_filename("A [New Story].mp4") == "A [New Story]"
    assert title_from_filename("[720p][AAC].mp4") is None
    assert title_from_filename("clip.mp4") is None
    assert title_from_filename("Once.Again.1080p.WEB-DL.x265.AAC.mkv") == "Once Again"
    assert title_from_filename(r"C:\private\Secret Folder\Once Again.mp4") == "Once Again"
    assert title_queries(r"C:\private\Secret Folder\Once Again.mp4") == []
    assert title_queries("x" * 5000) == []


@pytest.mark.parametrize("length", [1, 450, 1500])
def test_foreign_title_cycle_recovers_unique_work_with_bounded_search(length):
    cand = result("星際騎士傳")
    lookup = Lookup([cand])
    lookup.search.side_effect = lambda t, *a: [cand] if t == "星際騎士傳" else []
    variants = ["星際騎士傳", "星際騎士傳", "星際騎士传", "星際騎士传"]
    doc, log = run(
        lookup,
        [action("search_title", title=t) for t in variants] * 2,
        title="[Upload-Raws][風 ～星际骑士传～][1080P][HDTV][FLAC]",
        length=length,
    )
    assert doc["status"] == "saved" and "Mira" in doc["characters"]
    assert doc["source"] == cand["url"]
    assert doc["research_outcome"] == "partial"
    assert len(log["tool_calls"]) < 6
    assert lookup.fetch.call_count == 1
    queries = [c.args[0] for c in lookup.search.call_args_list]
    assert len(queries) == len(set(queries)) <= 4
    assert not any("Mira" in t or "1080" in t for t in queries)


def test_ambiguous_cycle_must_not_pick_first_source():
    lookup = Lookup([result(tag="a"), result(tag="b")])
    doc, log = run(lookup, [action("search_title", title="Sea of Stars")] * 7)
    assert doc["status"] == "skipped" and doc["research_outcome"] == "ambiguous"
    assert len(log["tool_calls"]) < 6
    lookup.fetch.assert_not_called()


def test_embedded_latin_reading_requires_both_surrounding_title_segments():
    candidate = result("星〈HOSHI〉～雲中騎士～")
    for title, expected in [
        ("星 ~云中骑士~", "saved"),
        ("光 ~云中骑士~", "skipped"),
        ("星 ~云中武士~", "skipped"),
        ("星〈AKARI〉～雲中騎士～", "skipped"),
    ]:
        lookup = Lookup([candidate])
        doc, _ = run(lookup, [action("search_title", title=title)] * 6, title=title)
        assert doc["status"] == expected
        assert lookup.fetch.call_count == (1 if expected == "saved" else 0)


def test_repeated_blocked_action_stops_without_sending_unrelated_input():
    lookup = Lookup([])
    doc, log = run(lookup, [action("search_title", title="Mira needs help")] * 8)
    assert doc["status"] == "skipped" and doc["research_outcome"] == "no_match"
    assert len(log["tool_calls"]) < 6
    assert all(c.args[0] == "Sea of Stars" for c in lookup.search.call_args_list)
    assert "Mira needs help" not in str(log)


def test_skip_after_fetch_cannot_be_reversed_by_lore_writer():
    candidate = result()
    lookup = Lookup([candidate])
    lookup.collect_research_pages = Mock(return_value=[])
    doc, _ = run(
        lookup, [action("fetch_source", page=candidate["id"]), action("skip_research", reason="wrong year")]
    )
    assert doc["status"] == "skipped"
    lookup.collect_research_pages.assert_not_called()


def test_fetched_matching_source_survives_model_failure_but_unrelated_does_not():
    for title, status in [("Sea of Stars", "saved"), ("Tree", "skipped")]:
        candidate = result(title)
        doc, _ = run(
            Lookup([candidate]), [action("fetch_source", page=candidate["id"]), LLMError("unavailable")]
        )
        assert doc["status"] == status
        if status == "saved":
            assert doc["research_outcome"] == "partial"


def test_malformed_and_empty_calls_are_bounded():
    lookup = Lookup([])
    doc, log = run(
        lookup,
        [{"tool_calls": [{"name": "search_title", "arguments": ["oops"]}]}, {"content": ""}] * 3,
        limit=2,
    )
    assert doc["status"] == "skipped"
    assert len(log["tool_calls"]) <= 2


def test_rate_limit_honours_cooldown_and_reports_request_count(monkeypatch):
    response = Mock(status_code=429, headers={"Retry-After": "3600"})
    get = Mock(return_value=response)
    monkeypatch.setattr("app.lookup.httpx.get", get)
    doc, log = run(WikipediaLookup(), [action("search_title", title="Sea of Stars")] * 6)
    assert doc["status"] == "skipped" and doc["research_outcome"] == "unavailable"
    assert get.call_count == log["research_metrics"]["http_requests"] == 1


def test_localized_wikipedia_candidate_fetch_preserves_language(monkeypatch):
    lk = WikipediaLookup()
    requests = []

    def provider(url, params):
        requests.append((url, params))
        if "zh.wikipedia.org" in url and params.get("list") == "search":
            return {"query": {"search": [{"title": "水星之旅", "snippet": "動畫電影"}]}}
        if "zh.wikipedia.org" in url and params.get("prop") == "extracts|pageprops|info":
            return {"query": {"pages": {"1": {"title": "水星之旅", "extract": "演員 旅人"}}}}
        return {}

    monkeypatch.setattr(lk, "_get", provider)
    hits = lk.search("水星之旅")
    page = lk.fetch(hits[0]["id"])
    assert page["url"].startswith("https://zh.wikipedia.org/wiki/")
    assert "旅人" in page["text"]
    assert requests[0][0].startswith("https://zh.wikipedia.org")


def test_job_cache_reuses_successful_responses_and_keeps_stage_budgets_separate(monkeypatch):
    lookup = WikipediaLookup()
    get = Mock(return_value=Mock(status_code=200, json=lambda: {"result": True}))
    monkeypatch.setattr("app.lookup.httpx.get", get)
    request = ("https://en.wikipedia.org/w/api.php", {"titles": "Sea of Stars"})
    with lookup.research_job():
        with lookup.research_session({}, max_requests=1) as first:
            assert lookup._get(*request)["result"]
            with pytest.raises(LookupError):
                lookup._get(request[0], {"titles": "Another title"})
            assert first["http_limit"] == "requests"
        with lookup.research_session({}, max_requests=1) as second:
            assert lookup._get(*request)["result"]
            assert second["http_requests"] == 0 and second["http_cache_hits"] == 1
    with lookup.research_job(), lookup.research_session({}) as fresh:
        assert lookup._get(*request)["result"]
        assert fresh["http_requests"] == 1
    assert get.call_count == 2


def test_short_retry_is_charged_and_failed_responses_not_cached(monkeypatch):
    lookup = WikipediaLookup()
    get = Mock(
        side_effect=[
            Mock(status_code=503, headers={"Retry-After": "1"}),
            Mock(status_code=200, json=lambda: {"ok": True}),
        ]
    )
    monkeypatch.setattr("app.lookup.httpx.get", get)
    monkeypatch.setattr("app.lookup.time.sleep", lambda _duration: None)
    with lookup.research_session({}, max_requests=2) as metrics:
        for _ in range(2):
            assert lookup._get("https://www.wikidata.org/w/api.php", {})["ok"]
        assert metrics["http_requests"] == 2 and metrics["http_retries"] == 1
        assert metrics["http_cache_hits"] == 1


def test_recovery_matches_release_year_and_unifies_confirmed_entity():
    original = {**result(tag="original", description="1995 film"), "entity_id": "Q1"}
    alternate = {**result(tag="alternate", description="1995 film"), "entity_id": "Q1"}
    remake = {**result(tag="remake", description="2005 film"), "entity_id": "Q2"}
    lookup = Lookup([remake, original, alternate])
    doc, _ = run(lookup, [action("search_title")] * 6, title="Sea of Stars [1995]")
    assert doc["source_identity"]["entity_id"] == "Q1"
    assert doc["display_title"] == "Sea of Stars [1995]"
    assert lookup.fetch.call_count == 1


def test_recovery_rejects_unrelated_redirect_and_unattested_roster():
    for fetched, expected in [
        ({**source(result("Unrelated"))}, "skipped"),
        ({**source(result()), "characters": ["Mira", "Unattested"]}, "saved"),
    ]:
        lookup = Lookup([result()])
        lookup.fetch.side_effect = lambda *_: fetched
        doc, _ = run(lookup, [action("fetch_source", page="wiki:1"), LLMError("failed")])
        assert doc["status"] == expected
        assert "Unattested" not in doc["characters"]


def test_long_unbroken_article_is_bounded_and_samples_late_sections():
    text = "雪。" * 25000 + "End of story."
    pieces = _split_long(text, 95)
    assert "".join(pieces) == text and all(estimate_tokens(piece) <= 95 for piece in pieces)
    page = {"title": "Sea of Stars", "text": text, "language": "en", "url": "wiki:test"}
    llm = Mock()
    llm.chat.return_value = {"content": '{"note":"A sea voyage.","characters":["Fictional"]}'}
    log = {}
    doc = write_lore(
        llm, "job_test", page["title"], [page], "", "en", "none", False, page["url"], log, max_chunks=3
    )
    assert doc["characters"] == []
    assert log["lore_truncated"] > 0 and llm.chat.call_count == 4
    assert "End of story." in llm.chat.call_args_list[2].args[0][1]["content"]


def test_writer_failure_preserves_attested_evidence_and_excludes_private_responses():
    candidate = result()
    lookup = Lookup([candidate])
    lookup.collect_research_pages = Mock(return_value=[source(candidate)])
    doc, log = run(
        lookup,
        [
            action("fetch_source", page=candidate["id"]),
            action("save_background_document", source=candidate["id"], characters=["Mira"]),
            {"content": "private invalid JSON"},
            {"content": "private invalid JSON"},
        ],
    )
    assert doc["characters"] == ["Mira"] and doc["research_outcome"] == "partial"
    assert log["writer_errors"] and "private invalid JSON" not in str(log)


def test_large_tool_result_preserves_valid_json_and_source_id():
    fetched = {**source(result()), "characters": [f"Person {i}" for i in range(500)]}
    serialized = _tool_message(fetched)
    data = json.loads(serialized)
    assert len(serialized) <= 4200 and data["id"] == fetched["id"]
    assert data["truncated"] and data["characters"]
    assert len(fetched["characters"]) == 500


def test_linked_original_language_writer_keeps_short_lines_and_matching_revision():
    candidate = result()
    lookup = Lookup([candidate])
    lookup.fetch.side_effect = lambda *_: {**source(candidate), "entity_id": "Q20", "revision": 5}
    lookup.collect_research_pages = Mock(
        return_value=[
            {
                "title": "Sea of Stars",
                "language": "ja",
                "text": "Mira\n" * 20,
                "url": "https://ja.wikipedia.org/wiki/Sea",
                "role": "chosen_page",
                "revision": 34,
            }
        ]
    )
    doc, _ = run(
        lookup,
        [
            action("fetch_source", page=candidate["id"]),
            action("save_background_document", source=candidate["id"], characters=[]),
            {"content": '{"characters":["Mira"]}'},
        ],
    )
    assert doc["source"] == "https://ja.wikipedia.org/wiki/Sea"
    assert doc["source_identity"] == {
        "url": doc["source"],
        "language": "ja",
        "revision": 34,
        "entity_id": "Q20",
    }


def test_late_single_appearance_survives_a_large_recurring_cast():
    names = [f"Traveller{i}" for i in range(40)] + ["Mira"]
    dialogue = (" ".join(names[:-1]) + "\n") * 10 + "Mira arrived."
    candidate = result()
    lookup = Lookup([candidate])
    lookup.fetch.side_effect = lambda *_: {**source(candidate), "characters": names, "text": " ".join(names)}
    llm = Mock()
    llm.chat.side_effect = [
        action("fetch_source", page=candidate["id"]),
        action("save_background_document", source=candidate["id"], characters=names[:10]),
    ]
    doc = ResearchAgent(llm, lookup, Mock()).run(
        "job_test", "Sea of Stars", dialogue[:200], "none", False, dialogue=dialogue
    )["document"]
    assert doc["characters"] == names


def test_reuses_initial_extract_if_linked_language_lookup_fails():
    candidate = result()
    lookup = Lookup([candidate])
    lookup.collect_research_pages = Mock(side_effect=LookupError("provider unavailable"))
    doc, log = run(
        lookup,
        [
            action("fetch_source", page=candidate["id"]),
            action("save_background_document", source=candidate["id"], characters=[]),
            {"content": '{"characters":["Mira"]}'},
        ],
    )
    assert doc["research_outcome"] == "partial"
    assert doc["characters"] == ["Mira"] and log["used_initial_extract"]
    assert lookup.fetch.call_count == lookup.collect_research_pages.call_count == 1


@pytest.mark.parametrize("args", [{}, {"page": "unknown"}, {"url": "https://other.invalid/private"}])
def test_repeated_missing_or_invalid_fetch_uses_only_unique_matching_provider_id(args):
    candidate = result("星〈HOSHI〉～雲中騎士～", tag="verified")
    lookup = Lookup([result("Unrelated"), candidate])
    doc, log = run(lookup, [action("fetch_source", **args)] * 2, title="星 ~云中骑士~")
    assert doc["research_outcome"] == "partial" and doc["characters"] == ["Mira"]
    assert log["research_metrics"]["resolved_by_title"]
    lookup.fetch.assert_called_once_with(candidate["id"], None)
    assert "other.invalid" not in str(log)


def test_empty_fetch_never_selects_ambiguous_work():
    lookup = Lookup([result(tag="a"), result(tag="b")])
    doc, _ = run(lookup, [action("fetch_source")] * 2)
    assert doc["research_outcome"] == "ambiguous"
    lookup.fetch.assert_not_called()


@pytest.mark.parametrize("first", ["work", "series"])
def test_repeated_fetch_recovers_only_linked_series_after_empty_work(first):
    work = {**result(tag="work"), "series": "Ocean Tales"}
    series = {**result("Ocean Tales", tag="series"), "series": "Ocean Tales", "role": "series"}
    unrelated = {**result("Other Tales", tag="other"), "series": "Other Tales", "role": "series"}
    lookup = Lookup([work, unrelated, series])
    lookup.fetch.side_effect = lambda ref, _lang: (
        source(series) if ref == series["id"] else {**work, "text": ""}
    )
    doc, log = run(lookup, [action("fetch_source", page="wiki:" + first)] * 2)
    assert doc["research_outcome"] == "partial"
    assert doc["source"] == series["url"] and log["research_metrics"]["used_linked_series"]
    expected = ["wiki:work", "wiki:series"] if first == "work" else ["wiki:series"]
    assert [c.args[0] for c in lookup.fetch.call_args_list] == expected


def test_empty_entity_does_not_authorize_unrelated_series():
    work = {**result(tag="work"), "series": "Ocean Tales"}
    unrelated = {**result("Other Tales", tag="other"), "series": "Other Tales", "role": "series"}
    lookup = Lookup([work, unrelated])
    lookup.fetch.side_effect = lambda *_: {**work, "text": ""}
    doc, _ = run(lookup, [action("fetch_source", page=work["id"])] * 2)
    assert doc["status"] == "skipped"
    lookup.fetch.assert_called_once_with(work["id"], None)


def test_repeated_bad_reference_reads_linked_article_even_without_structured_roster():
    work = result("星〈HOSHI〉～雲中騎士～")
    lookup = Lookup([work])
    lookup.fetch.side_effect = lambda *_: {**work, "text": "A film about adventure."}
    lookup.collect_research_pages = Mock(
        return_value=[{**source(work), "language": "ja", "role": "chosen_page"}]
    )
    doc, log = run(
        lookup,
        [action("fetch_source", page="bad")] * 2 + [{"content": '{"characters":["Mira"]}'}],
        title="星 ~云中骑士~",
    )
    assert doc["characters"] == ["Mira"] and doc["research_outcome"] == "partial"
    assert log["research_metrics"]["linked_pages"] == 1


@pytest.mark.parametrize("linked_id", ["Q7", "Q8"])
def test_entity_without_english_article_checks_spoken_language_sitelink_and_redirects(monkeypatch, linked_id):
    lookup = WikipediaLookup()
    monkeypatch.setattr(lookup, "_entity", lambda *_: {"sitelinks": {"jawiki": {"title": "星の海"}}})
    get = Mock(
        return_value={
            "query": {
                "pages": {
                    "1": {
                        "pageprops": {"wikibase_item": linked_id},
                        "title": "星の海",
                        "extract": "A sea voyage.",
                        "lastrevid": 25,
                    }
                }
            }
        }
    )
    monkeypatch.setattr(lookup, "_get", get)
    with lookup.research_session({}, source_language="ja"):
        page = lookup.fetch("wikidata:Q7")
    assert get.call_args.args[0].startswith("https://ja.wikipedia.org/")
    assert ("A sea voyage." in page["text"]) == (linked_id == "Q7")
    if linked_id == "Q7":
        assert page["language"] == "ja" and page["revision"] == 25
