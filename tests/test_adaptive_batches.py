"""Prompt budgeting, local recovery and provider limits without a running model."""

import json
from unittest.mock import Mock

import httpx
import pytest

from app.grammar import GrammarChecker
from app.llm import LLMError, OllamaClient, OpenAICompatibleClient, context_required
from app.progress import WorkProgress, track_work
from app.translate import Translator


def cues(text, count=16):
    return [
        {"id": i, "start": i, "end": i + 1, "text": text, "source_text": text}
        for i in range(count)
    ]


class BudgetModel:
    def __init__(self, limit):
        self.limit = limit
        self.payloads = []

    def subtitle_context(self):
        return self.limit

    def chat(self, messages, *, json_mode, num_ctx, num_predict):
        assert json_mode and num_ctx == self.limit
        assert 0 < num_predict <= 4096
        assert context_required(messages, num_predict=num_predict) <= self.limit
        payload = json.loads(messages[1]["content"])
        self.payloads.append(payload)
        return {"content": json.dumps({"cues": payload["cues"]})}


@pytest.mark.parametrize("mode", ["translate", "bilingual", "review", "focused"])
def test_adapts_before_dispatch_and_preserves_context_and_coverage(mode):
    model = BudgetModel(4096)
    tracker = WorkProgress(Mock())
    source = cues("字幕" * 60)
    ids = list(range(1, 16, 2)) if mode == "focused" else list(range(16))
    history = []
    checker = GrammarChecker(model)
    with track_work(tracker):
        if mode == "translate":
            result = Translator(model).translate(source, None, "en", progress=history.append)
        elif mode == "bilingual":
            result = checker.review_finished(source, None, progress=history.append)
        else:
            selected = set(ids) if mode == "focused" else None
            result = checker.check(source, None, only_ids=selected, progress=history.append)
    assert result["coverage"] == {"requested": len(ids), "completed": len(ids), "unresolved_ids": []}
    assert history == sorted(history) and history[-1] == 1
    assert tracker.retries == 0
    assert all(0 < len(p["cues"]) < 8 for p in model.payloads)
    assert [row["id"] for p in model.payloads for row in p["cues"]] == ids
    for p in model.payloads:
        rows = p["cues"]
        if mode == "focused":
            for row in rows:
                assert row["before"][-1]["id"] == row["id"] - 1
                if row["id"] < 15:
                    assert row["after"][0]["id"] == row["id"] + 1
        else:
            if rows[0]["id"]:
                assert p["context_before"][-1]["id"] == rows[0]["id"] - 1
            if rows[-1]["id"] < 15:
                assert p["context_after"][0]["id"] == rows[-1]["id"] + 1


def test_small_windows_expand_again_for_short_dialogue_up_to_user_limit():
    model = BudgetModel(3072)
    rows = cues("Hello")
    for row in rows[:4]:
        row["text"] = "文" * 180
    Translator(model, window_size=5).translate(rows, None, "en")
    sizes = [len(p["cues"]) for p in model.payloads]
    assert sizes[0] < 5 and max(sizes) == 5


def test_pathological_line_cannot_block_its_neighbours():
    model = BudgetModel(4096)
    rows = cues("Short line", 3)
    rows[1]["text"] = "話" * 20000
    result = Translator(model).translate(rows, None, "en")
    assert result["coverage"]["unresolved_ids"] == [1]
    assert result["texts"][1] == rows[1]["text"]
    assert [row["id"] for p in model.payloads for row in p["cues"]] == [0, 2]


def test_failed_group_only_retries_its_own_members_and_records_retries():
    model = BudgetModel(4096)
    send = model.chat
    tracker = WorkProgress(Mock())

    def fail_once(messages, **kwargs):
        reply = send(messages, **kwargs)
        if len(model.payloads) == 1:
            raise LLMError("context overflow")
        return reply

    model.chat = fail_once
    with track_work(tracker):
        result = Translator(model, window_size=4).translate(cues("Hi", 8), None, "es")
    assert [len(p["cues"]) for p in model.payloads] == [4, 2, 2, 4]
    assert result["coverage"]["completed"] == 8
    assert tracker.retries == 2


def test_reuses_matching_active_context_and_caps_replies(monkeypatch):
    get = Mock(return_value=httpx.Response(200, json={"models": [
        {"model": "example:large", "context_length": 8192},
        {"name": "example:latest", "context_length": 3072},
    ]}))
    monkeypatch.setattr(httpx, "get", get)
    sizes = []

    def post(url, **kwargs):
        assert url.endswith("/api/chat")
        body = kwargs["json"]
        options = body["options"]
        sizes.append(options["num_ctx"])
        assert 0 < options["num_predict"] <= 4096
        rows = json.loads(body["messages"][1]["content"])["cues"]
        return httpx.Response(200, json={"message": {"content": json.dumps({"cues": rows})}})

    monkeypatch.setattr(httpx, "post", post)
    result = Translator(OllamaClient("http://localhost", "example")).translate(cues("Hi"), None, "en")
    assert result["coverage"]["completed"] == 16
    assert sizes == [3072, 3072]
    assert get.call_count == 1


def test_cold_model_uses_configured_limit_and_metadata_failure_is_nonfatal(monkeypatch):
    monkeypatch.setattr(httpx, "get", Mock(return_value=httpx.Response(200, json={"models": []})))
    info = {"general.architecture": "text", "text.context_length": 3072, "vision.context_length": 128}
    post = Mock(side_effect=[
        httpx.Response(200, json={"model_info": info, "parameters": "num_ctx 8192"}),
        httpx.Response(200, json={"model_info": info, "parameters": "num_ctx 2048"}),
        httpx.ConnectError("offline"),
    ])
    monkeypatch.setattr(httpx, "post", post)
    model = OllamaClient("http://localhost", "example")
    assert [model.subtitle_context() for _ in range(3)] == [3072, 2048, 4096]
    assert all(call.args[0].endswith("/api/show") for call in post.call_args_list)
    assert model.request_count == 0


def test_context_overflow_retries_the_group_without_reloading_a_larger_context(monkeypatch):
    model = OllamaClient("http://localhost", "example")
    monkeypatch.setattr(model, "subtitle_context", lambda: 4096)
    sizes = []

    def post(url, *, json, **kwargs):
        sizes.append(json["options"]["num_ctx"])
        if len(sizes) == 1:
            return httpx.Response(400, text="context length")
        return httpx.Response(200, json={"message": {"content": json["messages"][1]["content"]}})

    monkeypatch.setattr(httpx, "post", post)
    result = Translator(model).translate(cues("Hello", 2), None, "es")
    assert result["coverage"]["completed"] == 2
    assert sizes == [4096, 4096, 4096]


def test_provider_compatibility_keeps_reply_bound_and_counts_attempts(monkeypatch):
    tracker = WorkProgress(Mock())
    sent = []

    def post(url, *, json, **kwargs):
        sent.append(dict(json))
        if "max_tokens" in json:
            return httpx.Response(400, text="Use max_completion_tokens instead of max_tokens")
        if "response_format" in json:
            return httpx.Response(400, text="Unsupported response_format")
        answer = {"message": {"content": json["messages"][1]["content"]}}
        return httpx.Response(200, json={"choices": [answer]})

    monkeypatch.setattr(httpx, "post", post)
    with track_work(tracker):
        model = OpenAICompatibleClient("http://localhost", "example")
        result = Translator(model).translate(cues("Hello", 2), None, "es")
    assert result["coverage"]["completed"] == 2
    assert sent[0]["max_tokens"] == sent[2]["max_completion_tokens"]
    assert tracker.retries == 2
