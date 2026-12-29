"""Regression coverage for the optional source check. No network or production media."""
import json
from copy import deepcopy

import pytest

from app.llm import LLMError
from app.speech import HttpSpeechClient, SpeechError
from app.source_review import _second_readings, audio_windows, review_source


def line(text, i=1):
    return dict(id=i, text=text, start=i-1, end=i)


def edit(before, after, kind="speech", i=1):
    return dict(id=i, before=before, after=after, kind=kind, reason="Context and sound")


class Reviewer:
    def __init__(self, edits):
        self.requests = []
        self.edits = edits

    def chat(self, messages, **options):
        self.requests.append(json.loads(messages[-1]["content"]))
        if isinstance(self.edits, Exception):
            raise self.edits
        assert options["json_mode"] is True
        return {"content": json.dumps({"edits": self.edits})}


def check(cues, edits, alt="", doc=None, language="ja"):
    repeats = [[line(alt)]] if alt else []
    client = Reviewer(edits)
    records, report = review_source(client, cues, doc, language, repeats, lambda *_: None)
    return records, report, client.requests


def test_correction_requires_context_and_separate_supported_reading():
    cues = [line("雨がある"), line("一つ食べる？", 2)]
    snapshot = deepcopy(cues)
    edits = [edit("雨", "飴")]
    records, report, _ = check(cues, edits)
    assert records[0]["kind"] == "grammar_flag" and report["changes"] == 0
    assert cues == snapshot
    records, report, batches = check(cues, edits, "飴がある")
    assert report["changes"] == 1 and records[0]["kind"] == "grammar_change"
    assert cues[0].pop("corrected_text") == "飴がある"
    assert cues == snapshot
    assert batches[0]["lines"] == [
        dict(id=1, text="雨がある", alternate="飴がある"), dict(id=2, text="一つ食べる？")
    ]


@pytest.mark.parametrize("before,after,kind", [
    ("夕方に来た", "来た", "speech"),
    ("来た", "夕方に来た", "speech"),
    ("それを教えてくれてありがとう", "それを覚えてくれてありがとう", "speech"),
    ("天気", "転機", "uncertain"),
    ("天気", "転機", "name"),
    ("天気", "転機", "term"),
    ("雨だ", "飴ではない", "speech"),
    ("雨さん", "飴さん", "speech"),
    ("２個の雨", "３個の飴", "speech"),
    ("雨がある", "<b>飴</b>がある", "speech"),
    ("They cannot rest", "They can rest", "speech"),
    ("The planet", "The plant\n", "speech"),
    ("There is no time", "There is time", "speech"),
])
def test_dangerous_edits_are_flagged_even_if_replay_agrees(before, after, kind):
    cues = [line(before)]
    records, report, _ = check(cues, [edit(before, after, kind)], after,
                               language="en" if before.isascii() else "ja")
    assert cues == [line(before)]
    assert records[0]["kind"] == "grammar_flag" and records[0]["reason"].startswith("Check speech")
    assert report["flags"] == 1 and report["changes"] == 0


def test_credits_are_context_not_authority_to_guess_a_name():
    doc = {"translations": {"characters": [
        dict(source="花子", credit="中野花子", reading_url="one", evidence_url="two"),
        dict(source="花湖", credit="unconfirmed"),
    ]}}
    for kind in ("name", "speech", "uncertain"):
        cues = [line("華子")]
        _, report, requests = check(cues, [edit("華子", "花子", kind)], "花子", doc)
        assert requests[0]["credits"] == ["花子"]
        assert report["changes"] == 0


def test_letter_requires_the_specific_term_and_another_mention():
    original = "絵チームが来た"
    proposed = "A チームが来た"
    for other, terms, expected in [("A 3", ["Aチーム"], 1), ("A 3", ["A支部"], 0), ("別", ["Aチーム"], 0)]:
        cues = [line(original), line(other, 2)]
        _, report, _ = check(cues, [edit(original, proposed, "term")], proposed, {"terms": terms})
        assert report["changes"] == expected


def test_overlapping_passes_do_not_borrow_next_line_or_punctuation_changes():
    cues = [line("同じ"), line("右", 2)]
    assert _second_readings(cues, [[line("同じ！"), line("左", 2), line("後", 3)]]) == {2: "左"}
    assert _second_readings(cues, [[line("後", 3)]]) == {}


@pytest.mark.parametrize("bad", [
    [edit("雨", "飴"), edit("雨", "飴")], [edit("雨", "飴", i=3)], [edit("他", "飴")],
    [edit("雨", "飴"), {"id": 2}], [{"id": True}], "malformed", LLMError("offline"),
])
def test_bad_optional_reply_does_not_lose_or_partly_rewrite_a_batch(bad):
    cues = [line("雨"), line("風", 2)]
    records, report, _ = check(cues, bad, "飴")
    assert cues == [line("雨"), line("風", 2)] and not records
    assert report["after"] == 2 and report["unresolved_ids"] == [1, 2]
    assert report["completed"] == 0


def test_long_review_reports_batch_coverage_and_limits_extra_audio():
    cues = [line(f"word {i}", i) for i in range(1, 211)]
    _, report, batches = check(cues, [], language="en")
    assert [c["id"] for batch in batches for c in batch["lines"]] == list(range(1, 211))
    assert report["completed"] == 210 and report["after"] == 0
    assert all(len(batch["lines"]) <= 24 for batch in batches)
    assert not audio_windows(cues, 210)
    windows = audio_windows([line("先生と田中さん", i) for i in range(1, 3600, 12)], 3600)
    assert len(windows) == 24 and all(0 <= a < b <= 3600 and b-a <= 22 for a, b in windows)


def test_bounded_audio_replay_reuses_exact_checkpoint_and_survives_service_failure(tmp_path, monkeypatch):
    from test_speech_recovery import audio, word

    client = HttpSpeechClient("http://speech.invalid")
    wav = audio(tmp_path, 50)
    result = dict(words=[word("佐藤さん", 10, 11)], duration=50, language="ja",
                  language_source="requested", _speech_key="audio-1")
    calls = []

    def recognize(piece, requested):
        assert piece.is_file() and requested == "ja"
        calls.append(requested)
        return {"words": [word("サトウ", 1.5, 1.9), word("さん", 1.9, 2.4)]}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    for _ in range(2):
        answers = client.review_windows(wav, tmp_path, result, lambda *_: None)
        assert answers[0][0]["start"] == 10
    assert calls == ["ja"]
    result["_speech_key"] = "audio-2"

    def unavailable(*_):
        raise SpeechError("service unavailable")

    monkeypatch.setattr(client, "_post_chunk", unavailable)
    assert client.review_windows(wav, tmp_path, result, lambda *_: None) == []
    assert result["words"][0]["text"] == "佐藤さん"


@pytest.mark.parametrize("mode,preprocess", [
    ("off", True), ("focused", True), ("full", False), ("full", True)
])
def test_only_full_speech_jobs_review_and_extra_listen_requires_preprocessing(
    make_client, sample_video, monkeypatch, mode, preprocess
):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    http = HttpSpeechClient("http://speech.invalid")
    pipe.speech = http
    events = []
    monkeypatch.setattr(pipe.llm, "subtitle_context", lambda: 4096, raising=False)
    chat = pipe.llm.chat
    monkeypatch.setattr(pipe.llm, "chat", lambda messages, num_predict=None, num_ctx=None, **kw: chat(messages, **kw))
    monkeypatch.setattr(http, "transcribe", lambda *args, **kwargs: {
        "words": [dict(text="Hello", start=.2, end=.7)], "language": "en", "duration": 4,
    })
    monkeypatch.setattr(http, "review_windows", lambda *args: events.append("audio") or [])
    monkeypatch.setattr(http, "release", lambda: events.append("release") or True)

    def inspect(*args):
        events.append("review")
        return [], {"check": "source_transcript_review", "after": 0}

    monkeypatch.setattr("app.source_review.review_source", inspect)
    response = client.post("/api/v1/jobs", files={"file": ("story.mp4", sample_video.read_bytes())},
                           data=dict(review_mode=mode, research_enabled="false",
                                     audio_preprocessing=str(preprocess).lower()))
    jid = response.json()["job_id"]
    pipe.run_job(jid)
    job = pipe.db.get_job(jid)
    assert job["status"] == "done", job["error"]
    expected = ["audio"] if mode == "full" and preprocess else []
    expected.append("release")
    if mode == "full":
        expected.append("review")
    assert events == expected
