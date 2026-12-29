"""Language quality and recovery checks with local, deterministic services."""

import json
from unittest.mock import Mock

from app.grammar import GrammarChecker, focused_review_ids
from app.knowledge import KnowledgeStore
from app.llm import LLMError, OllamaClient, OpenAICompatibleClient, _context_size
from app.name_lookup import _PageCache, _extract_source_names, protect_verified_spans, resolve_names
from app.spaced_numbers import correct_spaced_number, join_spaced_digits
from app.support_apply import window_support
from app.translate import Translator


def reply(data):
    return {"content": json.dumps(data, ensure_ascii=False)}


def test_verified_span_preserves_neighbouring_edits():
    cues = [{"id": 1, "text": "歡迎 Mina 到新店"}, {"id": 2, "text": "已重新翻譯"}]
    confirmed = [{"cue_id": i, "source_name": "Mina", "confirmed": "米娜"} for i in (1, 2)]
    changes, unresolved = protect_verified_spans(cues, confirmed, {1: "歡迎 米娜 到商店", 2: "米娜 到商店"})
    assert cues[0]["text"] == "歡迎 米娜 到新店"
    assert len(changes) == 1
    assert cues[1]["text"] == "已重新翻譯"
    assert [r["cue_id"] for r in unresolved] == [2]


def test_no_evidence_is_not_confirmation():
    service = Mock()
    service.chat.return_value = reply(
        {
            "items": [
                {"cue_id": 1, "original_name": "Alex", "translated_span": "Alex", "kind": "character name"}
            ]
        }
    )
    lookup = Mock()
    lookup.search.return_value = []
    out = resolve_names(
        service,
        lookup,
        None,
        [{"id": 1, "text": "Alex 早安", "source_text": "Good morning Alex"}],
        "A story",
        None,
        "English",
        "zh-Hant",
    )
    assert out["texts"][1] == "Alex 早安"
    assert out["log"]["confirmed"] == []
    assert out["log"]["coverage"]["unresolved"] == 1
    assert not out["log"]["replacements"]


def test_cache_requires_language_identity_freshness_and_evidence(tmp_path):
    store = KnowledgeStore(tmp_path)
    store.save_name(
        "Work", None, "Alex", "亞歷克斯", "zh-Hant", "https://example.test/a", source_language="en"
    )
    service = Mock()
    service.chat.return_value = reply(
        {
            "items": [
                {"cue_id": i, "original_name": "Alex", "translated_span": "Alex", "kind": "character name"}
                for i in [1, 2]
            ]
        }
    )
    lookup = Mock()
    cues = [{"id": i, "text": "Alex 早安", "source_text": "Good morning Alex"} for i in [1, 2]]
    progress = Mock()
    out = resolve_names(service, lookup, store, cues, "Work", None, "English", "zh-Hant", progress=progress)
    assert out["texts"] == {1: "亞歷克斯 早安", 2: "亞歷克斯 早安"}
    assert out["log"]["coverage"]["cache_hits"] == 1
    assert out["log"]["coverage"]["reused_decisions"] == 1
    progress.assert_called_with(1.0, "Name 1 of 1 · Mention 2 of 2 · 1 reused · 1 cached")
    assert out["log"]["coverage"]["verified"] == 2
    lookup.search.assert_not_called()
    assert not store.verified_names("Work", None, "fr", "zh-Hant")
    assert not store.verified_names("Work", None, "en", "ja")
    assert not store.verified_names("Work!", None, "en", "zh-Hant")
    assert not store.verified_names("Work", None, "en", "zh-Hant", max_age_days=0)


def test_fetch_once_per_entity_within_job():
    lookup = Mock()
    lookup.search.return_value = [{"id": "page:a", "title": "A"}]
    lookup.collect_research_pages.return_value = [{"url": "https://example.test/a", "text": "X"}]
    pages = _PageCache(lookup, "Work", "en", "zh-Hant", {})
    assert pages.get("Work Alex") == pages.get("Work Ben")
    pages.get(" work  alex ")
    assert lookup.search.call_count == 2
    assert lookup.collect_research_pages.call_count == 1


def test_name_extraction_recovers_only_failed_batch():
    cues = [{"id": i, "source_text": f"Name{i} " + "go " * 900, "text": f"Name{i}"} for i in range(1, 3)]
    model = Mock()

    def answer(messages, **kwargs):
        batch = json.loads(messages[1]["content"])["lines"]
        if "source_text" in batch[0]:
            assert [b["cue_id"] for b in batch] == [2]
            return reply({"names": [{"cue_id": 2, "span": "Name2"}]})
        if batch[0]["cue_id"] == 2:
            return reply({"wrong": []})
        return reply({"items": [{"cue_id": 1, "original_name": "Name1", "translated_span": "Name1"}]})

    model.chat.side_effect = answer
    log = {}
    names = _extract_source_names(model, cues, "en", "zh-Hant", log)
    assert {n["cue_id"] for n in names} == {1, 2}
    assert log["failed_batches"] == 1


def test_focused_uses_semantic_risk_signals_without_fixed_translations():
    cues = [
        {"id": 1, "text": "你不應該來", "source_text": "You should come.", "start": 1, "end": 3},
        {"id": 2, "text": "今天又要來ね", "source_text": "今日も来るね", "start": 3, "end": 5},
        {"id": 3, "text": "我們先走", "source_text": "Let's go first", "start": 5, "end": 7},
        {"id": 4, "text": "馬上就滿 10 年", "source_text": "Almost 10 years", "start": 7, "end": 9},
    ]
    assert focused_review_ids(cues, [], 42, target_language="zh-Hant") == {1, 2, 4}


def test_unavailable_review_does_not_expand_into_per_line_retries():
    cues = [{"id": i, "text": "Hello", "source_text": "Hello"} for i in range(65)]
    model = Mock()
    model.chat.side_effect = LLMError("cannot reach Ollama")
    reviewer = GrammarChecker(model)
    for method in (reviewer.review_finished, reviewer.check):
        model.reset_mock()
        result = method(cues, {})
        assert model.chat.call_count <= 2
        assert result["coverage"] == {"requested": 65, "completed": 0, "unresolved_ids": list(range(65))}
        assert result["texts"] == {i: "Hello" for i in range(65)}


def test_translation_retries_context_overflow_and_reports_missing_text():
    model = Mock()

    def chat(messages, **kwargs):
        rows = json.loads(messages[1]["content"])["cues"]
        if len(rows) > 1:
            raise LLMError("context limit")
        row = rows[0]
        return reply({"cues": [{"id": row["id"], "text": "Hola" if row["id"] == 1 else " "}]})

    model.chat.side_effect = chat
    result = Translator(model).translate(
        [{"id": i, "text": "Hi", "start": i, "end": i + 1} for i in [1, 2]], {}, "es"
    )
    assert result["coverage"] == {"requested": 2, "completed": 1, "unresolved_ids": [2]}
    assert result["texts"] == {1: "Hola", 2: "Hi"}
    assert model.chat.call_count <= 5


def test_signed_numbers_units_and_dates_are_not_fused():
    for value in ("-12 14", "Part 3 4", "5 6 7", "2021 2022", "1.5 200", "2025 01 03", "R2 3D"):
        assert join_spaced_digits(value) == value
    assert join_spaced_digits("1 234 567 kg") == "1234567 kg"
    assert join_spaced_digits("還有 3 6 個月") == "還有 36 個月"
    assert correct_spaced_number("3 6 個月", "3.6個月")[0] == "36個月"
    assert correct_spaced_number("3 6 個月", "50個月") == ("50個月", None)
    assert correct_spaced_number("-3 6 °C", "3.6 °C") == ("3.6 °C", None)


def test_bilingual_review_restores_polarity_and_blocks_changed_signed_quantity():
    model = Mock()
    model.chat.return_value = reply(
        {
            "cues": [
                {"id": 1, "text": "你做得到"},
                {"id": 2, "text": "氣溫是 12°C"},
            ]
        }
    )
    cues = [
        {"id": 1, "text": "你不可以", "source_text": "You can do it!"},
        {"id": 2, "text": "氣溫是 -12°C", "source_text": "It's -12°C."},
    ]
    checker = GrammarChecker(model)
    for method in (checker.review_finished, checker.check):
        result = method(cues, {}, target_language="zh-Hant")
        assert result["texts"] == {1: "你做得到", 2: "氣溫是 -12°C"}
        assert result["coverage"]["completed"] == 2


def test_linked_spelling_requires_entity_evidence():
    service, lookup = Mock(), Mock()
    lookup.search.return_value = [{"id": "Example", "title": "Example"}]
    for page_text, expected in [
        ("Alex (亞歷) lives near the shore.", "亞歷在家"),
        ("Alex lived nearby.\nAnother cast member played 亞歷.", "Alex在家"),
        ("Alexander (亞歷)", "Alex在家"),
    ]:
        lookup.collect_research_pages.return_value = [
            {"title": "Example", "url": "https://example.test/film", "text": page_text},
        ]
        service.chat.side_effect = [
            reply({"items": [{"cue_id": 1, "original_name": "Alex", "translated_span": "Alex"}]}),
            reply({"researched_name": "Alex", "target_form": "亞歷", "kind": "character name"}),
        ]
        result = resolve_names(
            service,
            lookup,
            None,
            [
                {"id": 1, "source_text": "Alex is home.", "text": "Alex在家"},
            ],
            "Example",
            None,
            "English",
            "zh-Hant",
        )
        assert result["texts"][1] == expected
        assert bool(result["log"]["confirmed"]) is (expected != "Alex在家")


def test_different_people_sharing_a_name_do_not_borrow_cached_form(tmp_path):
    store = KnowledgeStore(tmp_path)
    store.save_name(
        "Story", None, "Alex", "亞歷", "zh-Hant", "https://example.test/character", source_language="en"
    )
    service, lookup = Mock(), Mock()
    service.chat.return_value = reply(
        {
            "items": [
                {"cue_id": i, "original_name": "Alex", "translated_span": "Alex", "identity_hint": hint}
                for i, hint in [(1, "doctor"), (2, "artist")]
            ]
        }
    )
    cues = [{"id": i, "text": "Alex在家", "source_text": "Alex is home."} for i in (1, 2)]
    result = resolve_names(service, lookup, store, cues, "Story", None, "English", "zh-Hant")
    assert not result["log"]["confirmed"]
    assert result["log"]["coverage"]["unresolved"] == 2
    lookup.search.assert_not_called()


def test_verified_name_cannot_replace_prefix_of_another_name():
    cues = [{"id": 1, "text": "Anna said hello."}]
    checked = [{"cue_id": 1, "source_name": "Ann", "confirmed": "Anne"}]
    changes, unresolved = protect_verified_spans(cues, checked, {1: "Anne said hello."})
    assert not changes and unresolved
    assert cues[0]["text"] == "Anna said hello."


def test_new_research_does_not_inherit_an_unrelated_title_or_extend_expiry(tmp_path):
    store = KnowledgeStore(tmp_path)
    evidence = {
        "source": "https://example.test/a",
        "source_identity": {"entity_id": "Q123"},
        "display_title": "Story",
        "places": ["Hill"],
        "target_language": "fr",
    }
    store.save_title_lore("Story", None, "Setting", [], evidence=evidence)
    store.save_name("Story", None, "Alex", "Alex", "fr", "https://example.test/a", source_language="en")
    first = store.load_title("Story")
    assert store.fresh_title(first)
    assert not store.fresh_title({**first, "title_verified_at": "2010-01-01T00:00:00+00:00"})
    assert not store.fresh_title({"lore": "missing evidence"})
    assert first["places"] == ["Hill"]
    store.save_title_lore("Story", None, "Setting", [], evidence={"reused_saved_lore": True})
    assert store.load_title("Story")["title_verified_at"] == first["title_verified_at"]
    store.save_title_lore("Story", None, "New setting", [], evidence={"source": "https://example.test/b"})
    assert not store.verified_names("Story", None, "en", "fr")


def test_late_scene_gets_local_reference_under_small_prompt_budget():
    entries = [{"name": f"Role{n}", "translated": f"Person{n}"} for n in range(120)]
    entries.append({"name": "Miles", "translated": "邁爾斯"})
    prompt = window_support({"entries": entries, "lore": "X" * 9000}, [{"text": "Hello, Miles"}], budget=500)
    assert prompt["entries"] == [entries[-1]]
    assert len(json.dumps(prompt, ensure_ascii=False)) < 500


def test_local_context_budget_includes_tools_and_accounts_for_truncation(monkeypatch):
    from app import llm
    import pytest

    short = [{"role": "user", "content": "Hello"}]
    assert _context_size(short, [{"description": "X" * 18000}], None, 2048) > _context_size(
        short, None, None, 2048
    )
    busy, truncated = Mock(status_code=503, headers={"retry-after": "0"}), Mock(status_code=200)
    truncated.json.return_value = {"done_reason": "length"}
    post = Mock(side_effect=[busy, truncated])
    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(LLMError, match="truncated"):
        OllamaClient("http://localhost", "test").chat(short)
    assert post.call_count == 2


def test_context_overflow_is_recoverable_before_dispatch(monkeypatch):
    from app import llm
    import pytest

    post = Mock()
    monkeypatch.setattr(llm.httpx, "post", post)
    messages = [{"role": "user", "content": "大" * 40000}]
    for provider in (OllamaClient, OpenAICompatibleClient):
        with pytest.raises(LLMError, match="context limit") as exc:
            provider("http://localhost", "test").chat(messages)
        assert llm.can_reduce_request(exc.value)
    post.assert_not_called()
