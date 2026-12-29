"""Exercise the real media reader and the same queue/API as the desktop, with local AI doubles."""
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.progress import WorkProgress, note_retry, note_work, percent_for, plan_stages, track_work, work_weights
from app.titles import title_from_filename, title_queries
from conftest import wait_done
from test_api import AGENT_SAVE, LOOKUP
from test_embedded_media import EN, IT, _mux


@pytest.fixture
def movie(sample_video, tmp_path):
    media = tmp_path / "Multi track 字幕.mkv"
    _mux(sample_video, media, "srt", [("eng", "English", EN), ("ita", "Italian", IT)])
    return media


def inspect(local, movie):
    result = local.post("/api/v1/subtitle-tracks", data={"local_path": str(movie)})
    assert result.status_code == 200, result.text
    return result.json()


def prohibit_speech(pipe, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Embedded mode must not use audio or speech")
    monkeypatch.setattr("app.pipeline.extract_audio", fail)
    for name in ("transcribe", "release", "health"):
        monkeypatch.setattr(pipe.speech, name, fail)


def test_local_selection_runs_research_translation_review_and_export(make_client, movie, monkeypatch):
    client = make_client({"lookup": LOOKUP, "agent": AGENT_SAVE, "translate": [
        "oops", {"mode": "echo", "overrides": {"1": {"text": "Good morning!"}}},
    ]}, START_WORKER="false")
    pipe = client.app.state.pipeline
    prohibit_speech(pipe, monkeypatch)
    # The same local API origin and absolute stream index used by the desktop bridge.
    with TestClient(client.app, client=("127.0.0.1", 33001)) as local:
        assert local.get("/api/v1/health").json()["embedded_subtitles"]
        info = inspect(local, movie)
        assert [t["language"] for t in info["tracks"]] == ["en", "it"]
        assert not pipe.db.list_jobs()
        response = local.post("/api/v1/jobs", data={
            "local_path": str(movie), "subtitle_stream": info["tracks"][1]["index"],
            "subtitle_fingerprint": info["fingerprint"], "spoken_language": "auto",
            "title": "Final Fantasy VII", "target_language": "en", "review_mode": "full",
        })
        assert response.status_code == 202, response.text
        assert response.json()["audio_preprocessing"] is False
        jid = response.json()["job_id"]
        expected = ["reading-subtitles", "researching", "translating", "verifying-names", "double-checking"]
        assert local.get("/api/v1/jobs/" + jid).json()["planned_stages"] == expected
        writes = []
        real_update = pipe.db.update_job

        def record(job_id, **fields):
            if "percent" in fields:
                writes.append(fields)
            real_update(job_id, **fields)

        monkeypatch.setattr(pipe.db, "update_job", record)
        pipe.run_job(jid)
        job = local.get("/api/v1/jobs/" + jid).json()
        assert job["status"] == "done", job["error"]
        assert job["subtitle_stream"] == 3
        assert job["audio_preprocessing"] is False
        assert pipe.db.get_job(jid)["audio_preprocessing"] == 0
        assert job["spoken_language"] == "Italian"
        assert job["research_ran"] and job["translation_made"]
        assert job["planned_stages"] == expected
        assert list(job["quality"]["stage_seconds"]) == [*expected, "finalizing"]
        assert job["quality"]["subtitle_track"]["language"] == "it"
        assert job["quality"]["retries"] == 1
        assert job["quality"]["word_times"] is None
        assert not job["speech_info"]
        assert {e["stage"] for e in writes} == {*expected, "finalizing", "done"}
        pct = [e["percent"] for e in writes]
        assert pct == sorted(pct) and pct[-2] < pct[-1] == 100
        assert any(json.loads(w["work_progress"])["completed"] == 1
                   for w in writes if w["stage"] == "translating")
        assert "No aligned speech tokens" not in json.dumps(job["quality"])
        cues = local.get(f"/api/v1/jobs/{jid}/cues").json()["cues"]
        assert len(cues) == 1 and not cues[0].get("words")
        assert cues[0]["original_text"] == "Ciao a tutti! È un bel giorno."
        assert "00:00:00,970 --> 00:00:02,530" in local.get(job["downloads"]["original_srt"]).text
        assert "Good morning!" in local.get(job["downloads"]["translated_vtt"]).text
        folder = pipe.settings.data_dir / "jobs" / jid
        assert not list(folder.glob("*.wav")) and not (folder / "word_times.json").exists()


@pytest.mark.parametrize("target", ["none", "en"])
def test_file_upload_skip_models_when_only_exporting(make_client, movie, target, monkeypatch):
    client = make_client({"llm_fail": "not needed"})
    pipe = client.app.state.pipeline
    prohibit_speech(pipe, monkeypatch)
    result = client.post("/api/v1/jobs", files={"file": ("input.mkv", movie.read_bytes())},
                         data={"subtitle_stream": 2, "research_enabled": "false",
                               "review_mode": "off", "target_language": target})
    assert result.status_code == 202, result.text
    job = wait_done(client, result.json()["job_id"])
    assert job["status"] == "done", job["error"]
    assert job["planned_stages"] == ["reading-subtitles"]
    assert not job["translation_made"] and not job["research_ran"]
    assert job["quality"]["cue_count"] == 2
    assert not job["needs_review"]
    text = client.get(job["downloads"]["original_srt"]).text
    assert "00:00:00,630 --> 00:00:01,720" in text and "Hi there!" in text
    assert "00:00:02,520 --> 00:00:03,550" in text and "Good bye!" in text


def test_invalid_selection_changed_file_and_access_restriction(make_client, movie, sample_video, monkeypatch):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    prohibit_speech(pipe, monkeypatch)
    assert client.post("/api/v1/subtitle-tracks", data={"local_path": str(movie)}).status_code == 403
    with TestClient(client.app, client=("127.0.0.1", 33001)) as local:
        assert not inspect(local, sample_video)["tracks"]
        data = {"local_path": str(movie), "subtitle_stream": 2,
                "subtitle_fingerprint": inspect(local, movie)["fingerprint"]}
        for patch in [{"subtitle_stream": 0}, {"subtitle_stream": -1}, {"subtitle_stream": 1},
                      {"subtitle_stream": 88}, {"subtitle_fingerprint": "different"}]:
            assert local.post("/api/v1/jobs", data={**data, **patch}).status_code == 422
        assert not pipe.db.list_jobs()
        jid = local.post("/api/v1/jobs", data=data).json()["job_id"]
        movie.write_bytes(sample_video.read_bytes())
        pipe.run_job(jid)
        job = local.get("/api/v1/jobs/" + jid).json()
        assert job["status"] == "failed" and "changed" in job["error"]


def test_decline_track_preserves_speech_path(make_client, movie, monkeypatch):
    client = make_client()
    pipe = client.app.state.pipeline
    speech = Mock(wraps=pipe.speech.transcribe)
    monkeypatch.setattr(pipe.speech, "transcribe", speech)
    response = client.post("/api/v1/jobs", files={"file": ("movie.mkv", movie.read_bytes())},
                           data={"research_enabled": "false", "review_mode": "off"})
    job = wait_done(client, response.json()["job_id"])
    assert job["status"] == "done" and speech.call_count == 1
    assert job["subtitle_stream"] is None
    assert job["planned_stages"] == ["extracting", "preprocessing", "transcribing"]


def test_retry_state_is_job_local_and_plan_renormalizes():
    changes = []
    stats = WorkProgress(changes.append)
    with track_work(stats):
        note_work(4, 10, "lines")
        stats.advance()
        note_retry()
    note_retry()
    assert changes == [{"completed": 4, "total": 10, "unit": "lines", "retries": 1}]
    assert stats.advance()["total"] == 0
    plan = plan_stages(False, True, False, "off", embedded=True)
    weights = work_weights("off", True)
    assert percent_for(plan, "reading-subtitles", 0, weights=weights) == 0
    assert 0 < percent_for(plan, "translating", 0, weights=weights) < 10
    assert percent_for(plan, "translating", 1, weights=weights) > 50
    assert percent_for(plan, "finalizing", 1, weights=weights) == 99.9
    assert percent_for(plan, "done", weights=weights) == 100


def test_progress_uses_comparable_uncached_history_and_resists_outliers(tmp_path):
    from app.db import Database, now
    from app.progress import stage_weights
    db = Database(tmp_path / "progress.db")
    plan = ["extracting", "preprocessing"]
    for i, research in enumerate([2, 2, 700, 2, 3, 5]):
        sample = {"stage_seconds": {"extracting": research, "preprocessing": 1},
                  "checkpoints_reused": int(i == 3),
                  "research_outcome": "cached" if i == 4 else "saved"}
        db.create_job(dict(job_id=str(i), status="done", stage="done", review_mode="off" if i < 5 else "full",
                           planned_stages=json.dumps(plan), created_at=now(), updated_at=now(),
                           quality=json.dumps(sample)))
    history = db.stage_history("off", plan)
    assert len(history) == 3
    assert not db.stage_history("off", plan, audio_preprocessing=False)
    assert not db.stage_history("off", ["transcribing", *plan])
    weights = stage_weights(plan, "off", history)
    assert 66 < percent_for(plan, "extracting", 1, weights=weights) < 75
    db.close()


@pytest.mark.parametrize("status,confirmed", [(200, True), (503, False)])
def test_speech_release_checks_the_server_acknowledgement(monkeypatch, status, confirmed):
    from app.speech import HttpSpeechClient
    response = Mock(status_code=status)
    response.json.return_value = {"released": True}
    monkeypatch.setattr("app.speech.httpx.post", Mock(return_value=response))
    assert HttpSpeechClient("http://localhost").release() is confirmed
    response.json.return_value = {"released": False}
    assert HttpSpeechClient("http://localhost").release() is False


def test_bracketed_edition_and_multitrack_audio_are_not_research_subjects():
    assert title_from_filename("[Web-Raws][Winter at Home][Director's Cut][1080P][FLACx2].mkv") == "Winter at Home"
    assert title_queries("[The Forest][Extended Edition] [AACx3]") == ["The Forest"]
    assert title_from_filename("[Final Cut].mp4") == "Final Cut"
    assert title_from_filename("The Director's Cut.mp4") == "The Director's Cut"
    assert title_queries("Winter at Home The Movie Snowfall") == [
        "Winter at Home The Movie Snowfall", "Winter at Home: Snowfall"]
    assert title_queries("The Movie Inside") == ["The Movie Inside"]


def test_browser_inspection_is_single_use_and_never_launches_a_job(make_client, movie, monkeypatch):
    client = make_client()
    pipe = client.app.state.pipeline
    prohibit_speech(pipe, monkeypatch)
    result = client.post("/api/v1/subtitle-tracks", files={"file": ("film.mkv", movie.read_bytes())})
    assert result.status_code == 200, result.text
    meta = result.json()
    assert len(meta["tracks"]) == 2 and not pipe.db.list_jobs()
    params = {"upload_token": meta["upload_token"], "subtitle_stream": meta["tracks"][1]["index"],
              "subtitle_fingerprint": meta["fingerprint"], "review_mode": "off", "research_enabled": False}
    assert client.post("/api/v1/jobs", data={**params, "local_path": str(movie)}).status_code == 422
    created = client.post("/api/v1/jobs", data=params)
    assert created.status_code == 202, created.text
    job = wait_done(client, created.json()["job_id"])
    assert job["status"] == "done" and job["spoken_language"] == "Italian"
    assert job["quality"]["media"]["width"] == 160
    assert client.post("/api/v1/jobs", data=params).status_code == 410
    assert len(pipe.db.list_jobs()) == 1


def test_unknown_language_and_recovery_reuse_only_the_confirmed_track(make_client, sample_video, tmp_path, monkeypatch):
    media = tmp_path / "single.mkv"
    _mux(sample_video, media, "srt", [("und", "Dialogue", IT)])
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    prohibit_speech(pipe, monkeypatch)
    with TestClient(client.app, client=("127.0.0.1", 33001)) as local:
        meta = inspect(local, media)
        assert meta["tracks"][0]["language"] is None
        data = {"local_path": str(media), "subtitle_stream": 2, "spoken_language": "it",
                "subtitle_fingerprint": meta["fingerprint"], "target_language": "it",
                "research_enabled": False, "review_mode": "off"}
        jid = local.post("/api/v1/jobs", data=data).json()["job_id"]
        class Interrupted(BaseException):
            pass
        with monkeypatch.context() as m:
            m.setattr(pipe, "_finalize", Mock(side_effect=Interrupted))
            with pytest.raises(Interrupted):
                pipe.run_job(jid)
        extract = Mock(side_effect=AssertionError("Should have used the checkpoint"))
        monkeypatch.setattr("app.pipeline.extract_subtitles", extract)
        pipe.run_job(jid)
        job = local.get("/api/v1/jobs/" + jid).json()
        assert job["status"] == "done" and job["quality"]["checkpoints_reused"] == 1
        assert job["spoken_language"] == "Italian" and job["planned_stages"] == ["reading-subtitles"]
        extract.assert_not_called()
        assert not (pipe.settings.data_dir / "jobs" / jid / "recovery").exists()
