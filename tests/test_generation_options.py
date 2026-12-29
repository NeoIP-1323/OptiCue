"""Exercise the real queue with synthetic media and isolated model/lookup doubles."""
import json
import sqlite3
from unittest.mock import Mock

import pytest

from app.agent import relevant_names
from app.db import Database, SCHEMA
from app.grammar import GrammarChecker, focused_review_ids
from app.pipeline import research_excerpt
from app.progress import plan_stages
from conftest import wait_done
from test_api import AGENT_SAVE, LOOKUP, WORDS


def generate(client, video, *, research=False, review="off", target="none", title="Test Film"):
    with video.open("rb") as f:
        result = client.post("/api/v1/jobs", files={"file": ("clip.mp4", f, "video/mp4")}, data={
            "target_language": target, "review_mode": review, "research_enabled": str(research).lower(),
            "title": title,
        })
    assert result.status_code == 202, result.text
    job = wait_done(client, result.json()["job_id"])
    assert job["status"] == "done", job
    assert job["review_mode"] == review
    assert job["research_enabled"] is research
    assert job["stage_detail"] is None
    assert job["percent"] == 100
    assert job["planned_stages"] == plan_stages(bool(title), job["translation_made"], research, review)
    percents = [p for _, p in job["_seen"]]
    assert percents == sorted(percents)
    return job


@pytest.mark.parametrize("target", ["none", "en"])
def test_fast_transcript_skips_every_model_and_network_call(make_client, sample_video, target):
    # The long, wide line forces the technical (no model) splitting path.
    words = [{"text": "測試字幕", "start": i*.4, "end": i*.4+.3} for i in range(8)]
    client = make_client({"speech": {"language": "English", "words": words}})
    state = client.app.state
    pipe = state.pipeline
    pipe.llm.chat = Mock(side_effect=AssertionError("LLM should be idle"))
    pipe.lookup.search = Mock(side_effect=AssertionError("no online queries"))
    pipe.lookup.fetch = Mock(side_effect=AssertionError("no online downloads"))
    job = generate(client, sample_video, target=target)
    assert job["planned_stages"] == ["extracting", "preprocessing", "transcribing"]
    assert job["research_ran"] is False and job["research_summary"] is None
    for call in (pipe.llm.chat, pipe.lookup.search, pipe.lookup.fetch):
        call.assert_not_called()
    assert state.db.get_background(job["job_id"])["skip_reason"] == "disabled by user"
    assert not (state.settings.data_dir / "knowledge").exists()
    cues = state.db.get_cues(job["job_id"])
    assert len(cues) > 1
    assert all(c["translated_text"] is None for c in cues)
    assert all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:]))
    assert "".join(c["corrected_text"].replace("\n", "") for c in cues) == "測試字幕" * 8
    checks = {log["check"] for log in job["quality"]["checks"]}
    assert {"broken_timing", "reading_speed_and_line_length", "one_line_display_width"} <= checks
    assert not {"focused_subtitle_review", "whole_subtitle_sense_fix"} & checks
    output = state.settings.data_dir / "jobs" / job["job_id"]
    for name in ("corrected.srt", "corrected.vtt", "monitor.json", "word_times.json"):
        assert (output / name).stat().st_size > 0


def test_translation_without_research_finishes_names_in_the_initial_pass(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}})
    pipe = client.app.state.pipeline
    pipe.llm.chat = Mock(wraps=pipe.llm.chat)
    pipe.lookup.search = Mock(side_effect=AssertionError("no online queries"))
    job = generate(client, sample_video, target="zh-Hant")
    assert job["planned_stages"] == ["extracting", "preprocessing", "transcribing", "translating"]
    assert pipe.llm.chat.call_count == 1
    system = pipe.llm.chat.call_args.args[0][0]["content"]
    assert "transliterations" in system and "Do not translate those names" not in system
    pipe.lookup.search.assert_not_called()


def test_focused_preserves_clean_lines_and_uses_no_llm_for_clear_audio(make_client, sample_video):
    client = make_client()
    pipe = client.app.state.pipeline
    pipe.llm.chat = Mock(wraps=pipe.llm.chat)
    job = generate(client, sample_video, review="focused")
    pipe.llm.chat.assert_not_called()
    report = next(c for c in job["quality"]["checks"] if c["check"] == "focused_subtitle_review")
    assert report["signal"] == {"cues_read": 0, "total_cues": 1, "passes": 0, "flagged_line_rerun": False}


def test_focused_batches_only_flagged_lines_with_their_own_neighbors(make_client):
    pipe = make_client(START_WORKER="false").app.state.pipeline
    pipe.llm.chat = Mock(wraps=pipe.llm.chat)
    checker = GrammarChecker(pipe.llm, window_size=8, context_size=1)
    cues = [{"id": i, "text": f"Sentence {i}", "start": i, "end": i+1} for i in range(1, 52)]
    cues[2]["text"] = "Go go go!"
    cues[31]["source_text"] = "Sentence 23"
    flags = [{"kind": "translation_flag", "cue_id": 46, "reason": "translator unsure"}]
    ids = focused_review_ids(cues, flags, 42)
    assert ids == {3, 32, 46}
    result = checker.check(cues, None, only_ids=ids)
    assert set(result["texts"]) == ids
    assert pipe.llm.chat.call_count == 1
    payload = json.loads(pipe.llm.chat.call_args.args[0][1]["content"])
    assert "whole_subtitle" not in payload
    assert [c["id"] for c in payload["cues"]] == [3, 32, 46]
    for c in payload["cues"]:
        assert c["before"][0]["id"] == c["id"] - 1
        assert c["after"][0]["id"] == c["id"] + 1


def test_focused_review_also_checks_suspicious_name_readings(make_client):
    pipe = make_client(START_WORKER="false").app.state.pipeline
    checker = GrammarChecker(pipe.llm)
    doc = {"status": "saved", "characters": ["Cloud"], "places": [], "terms": []}
    cues = [{"id": 1, "text": "Clod is here."}, {"id": 2, "text": "Cloud is here."}]
    result = checker.check(cues, doc, only_ids=set(), spoken_language="English", target_language="none")
    assert set(result["texts"]) == {1}


@pytest.mark.parametrize("mode", ["off", "focused", "full"])
def test_research_and_verified_names_survive_every_review_mode(make_client, sample_video, monkeypatch, mode):
    script = {"speech": {"words": WORDS}, "lookup": LOOKUP, "agent": AGENT_SAVE}
    client = make_client(script)
    pipe = client.app.state.pipeline
    pipe.lookup.search = Mock(wraps=pipe.lookup.search)
    observed = []
    initial = pipe._set_stage

    def progress(job_id, stage, fraction=0.0, detail=None):
        initial(job_id, stage, fraction, detail)
        row = pipe.db.get_job(job_id)
        observed.append((stage, row["percent"], row["stage_detail"]))

    pipe._set_stage = progress
    resolve = Mock(return_value={
        "texts": {1: "克勞德等等我"},
        "log": {"confirmed": [{"cue_id": 1, "source_name": "Clod", "confirmed": "克勞德"}],
                "replacements": [{"cue_id": 1, "original": "Clod", "corrected": "克勞德"}]},
    })
    monkeypatch.setattr("app.name_lookup.resolve_names", resolve)
    if mode != "off":
        # Simulate an overzealous model undoing the name check.
        monkeypatch.setattr(GrammarChecker, "check", lambda *a, **kw: {
            "texts": {1: "Clod等等我"}, "records": [], "rejected": []})
    job = generate(client, sample_video, title="Final Fantasy VII", target="zh-Hant", research=True, review=mode)
    assert "verifying-names" in job["planned_stages"]
    assert ("double-checking" in job["planned_stages"]) == (mode != "off")
    assert list(dict.fromkeys(row[0] for row in observed)) == [*job["planned_stages"], "finalizing"]
    assert [r[1] for r in observed] == sorted(r[1] for r in observed)
    assert resolve.call_count == 1
    assert pipe.lookup.search.call_count == 1  # Initial title lookup shared with search_title.
    assert "names checked" in job["research_summary"]
    assert pipe.db.get_cues(job["job_id"])[0]["translated_text"] == "克勞德等等我"


def test_research_samples_entire_episode_and_prefers_recurring_names():
    cues = [{"text": f"Dialogue {i}"} for i in range(101)]
    snippet = research_excerpt(cues)
    assert len(snippet) <= 800 and "Dialogue 0" in snippet and "Dialogue 100" in snippet
    assert any(40 <= int(line.split()[1]) < 60 for line in snippet.splitlines())
    assert relevant_names(["Ann", "Yuri", "Cloud Strife", "Leo", "莉玖"],
                          "Annual meeting with Cloud. Yuri calls Yuri. 莉玖") == ["Yuri", "Cloud Strife", "莉玖"]


def test_audio_preprocessing_is_snapshotted_and_independent(make_client, sample_video, monkeypatch):
    client = make_client({"speech": {"words": WORDS}, "lookup": LOOKUP, "agent": AGENT_SAVE},
                         START_WORKER="false")
    assert client.get("/api/v1/health").json()["audio_preprocessing"] is True
    pipe = client.app.state.pipeline
    pipe.speech.transcribe = Mock(wraps=pipe.speech.transcribe)
    mix = Mock(return_value=[])
    monkeypatch.setattr("app.audio._dialogue_mix", mix)
    jobs = []
    for option in ("false", None):
        fields = {"title": "Final Fantasy VII", "review_mode": "focused", "research_enabled": "true"}
        if option is not None:
            fields["audio_preprocessing"] = option
        response = client.post("/api/v1/jobs", files={"file": ("input.mp4", sample_video.read_bytes())},
                               data=fields)
        assert response.status_code == 202
        assert response.json()["audio_preprocessing"] is (option is None)
        jobs.append(response.json()["job_id"])
    assert [r["audio_preprocessing"] for r in client.get("/api/v1/jobs").json()["jobs"]] == [True, False]
    for enabled, job_id in zip((False, True), jobs):
        assert pipe.db.get_job(job_id)["audio_preprocessing"] == int(enabled)
        pipe.run_job(job_id)
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        assert job["status"] == "done", job["error"]
        assert job["audio_preprocessing"] is job["speech_info"]["audio_preprocessing"] is enabled
        assert job["research_ran"] and job["review_mode"] == "focused"
        expected = ["extracting", "transcribing", "researching", "double-checking"]
        if enabled:
            expected.insert(1, "preprocessing")
        assert job["planned_stages"] == expected
        assert ("preprocessing" in job["quality"]["stage_seconds"]) is enabled
        assert pipe.speech.transcribe.call_args.kwargs["audio_preprocessing"] is enabled
        assert mix.call_count == int(enabled)
        assert client.get(job["downloads"]["original_srt"]).status_code == 200


def test_disabling_audio_preprocessing_skips_empty_full_pass_retry(make_client, sample_video):
    client = make_client({"speech": {"words": []}}, START_WORKER="false")
    pipe = client.app.state.pipeline
    pipe.speech.transcribe = Mock(wraps=pipe.speech.transcribe)
    result = client.post("/api/v1/jobs", files={"file": ("input.mp4", sample_video.read_bytes())},
                         data={"audio_preprocessing": "false"})
    job_id = result.json()["job_id"]
    pipe.run_job(job_id)
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["status"] == "failed" and job["failed_stage"] == "transcribing"
    assert pipe.speech.transcribe.call_count == 1 and pipe.speech.released == 1


def test_old_queued_jobs_get_safe_defaults_and_keep_their_data(tmp_path):
    path = tmp_path / "old.sqlite"
    legacy = sqlite3.connect(path)
    legacy.executescript(SCHEMA)
    legacy.execute("ALTER TABLE jobs ADD COLUMN subtitle_stream INTEGER")
    legacy.execute("INSERT INTO jobs(job_id,status,stage,subtitle_stream,created_at,updated_at) "
                   "VALUES ('embedded','done','done',0,'now','now')")
    legacy.execute("INSERT INTO jobs(job_id,status,stage,title,created_at,updated_at) "
                   "VALUES ('sample','queued','uploaded','Film','now','now')")
    legacy.commit()
    legacy.close()
    for _ in range(2):
        db = Database(path)
        job = db.get_job("sample")
        assert job["title"] == "Film" and job["status"] == "queued"
        assert job["review_mode"] == "full" and job["research_enabled"] and not job["release_models"]
        assert job["audio_preprocessing"] == 1
        assert db.get_job("embedded")["audio_preprocessing"] == 0
        db.close()
