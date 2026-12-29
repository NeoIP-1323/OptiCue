"""Exercise safe retries and reconnection using temporary files and fake models."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from conftest import upload
from test_api import WORDS
from test_embedded_media import EN, _mux


def test_retry_reuses_checkpoint_and_options_and_publishes_once(make_client, sample_video, monkeypatch):
    client = make_client({"speech": {"words": WORDS, "language": "English"}}, START_WORKER="false")
    pipe = client.app.state.pipeline
    body = dict(target_language="zh-Hant", spoken_language="en", review_mode="off",
                research_enabled="false", audio_preprocessing="false")
    result = client.post("/api/v1/jobs", files={"file": ("Demo.mp4", sample_video.read_bytes())}, data=body)
    jid = result.json()["job_id"]
    path = "/api/v1/jobs/" + jid
    assert client.post(path + "/retry").status_code == 409  # already queued
    with monkeypatch.context() as m:
        m.setattr(pipe, "_finish", Mock(side_effect=RuntimeError("lost output drive")))
        pipe.run_job(jid)
    failed = client.get(path).json()
    assert failed["status"] == "failed" and failed["can_retry"]
    assert failed["original_filename"] == "Demo.mp4"
    assert "media_path" not in failed and "source_signature" not in failed
    resumed = client.post(path + "/retry", data={"target_language": "it", "review_mode": "full"})
    assert resumed.status_code == 202, resumed.text
    queued = resumed.json()
    assert queued["job_id"] == jid and queued["status"] == "queued"
    assert not queued["can_retry"] and queued["percent"] == 0
    assert queued["error"] is None and queued["failed_stage"] is None
    assert queued["requested_spoken_language"] == "en" and queued["target_language"] == "zh-Hant"
    assert not queued["audio_preprocessing"] and not queued["research_enabled"]
    assert queued["review_mode"] == "off"
    assert client.post(path + "/retry").status_code == 409
    pipe.run_job(jid)
    finished = client.get(path).json()
    assert finished["status"] == "done", finished.get("error")
    assert finished["quality"]["checkpoints_reused"] >= 1
    assert client.post(path + "/retry").status_code == 409
    assert len(pipe.db.list_jobs()) == 1
    assert client.get(finished["downloads"]["translated_srt"]).status_code == 200


@pytest.mark.parametrize("change", ["missing", "changed", "old"])
def test_retry_refuses_changed_deleted_or_unverifiable_files(make_client, sample_video, change):
    client = make_client(START_WORKER="false")
    db = client.app.state.db
    jid = upload(client, sample_video).json()["job_id"]
    db.update_job(jid, status="failed", error="old error")
    media = Path(db.get_job(jid)["media_path"])
    if change == "missing":
        media.unlink()
    elif change == "changed":
        media.write_bytes(b"other input")
    else:
        db.update_job(jid, source_signature=None)
    assert client.post(f"/api/v1/jobs/{jid}/retry").status_code == 409
    assert db.get_job(jid)["error"] == "old error" and not db.queued_jobs()


def test_validate_again_before_worker_reuses_data(make_client, sample_video):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    jid = upload(client, sample_video).json()["job_id"]
    pipe.db.update_job(jid, status="failed")
    assert client.post(f"/api/v1/jobs/{jid}/retry").status_code == 202
    Path(pipe.db.get_job(jid)["media_path"]).write_bytes(b"changed while queued")
    pipe.run_job(jid)
    job = pipe.db.get_job(jid)
    assert job["status"] == "failed" and "changed" in job["error"]


def test_retry_enqueued_only_once_under_contention(make_client, sample_video, monkeypatch):
    client = make_client(START_WORKER="false")
    db = client.app.state.db
    jid = upload(client, sample_video).json()["job_id"]
    db.update_job(jid, status="failed")
    submit = Mock()
    monkeypatch.setattr(client.app.state.worker, "submit", submit)
    monkeypatch.setattr(client.app.state.settings, "start_worker", True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: client.post(f"/api/v1/jobs/{jid}/retry"), range(3)))
    assert sorted(r.status_code for r in responses) == [202, 409, 409]
    submit.assert_called_once_with(jid)


def test_local_reconnect_private_stable_id_and_track_validation(make_client, tmp_path, sample_video):
    client = make_client(START_WORKER="false")
    db = client.app.state.db
    movie = tmp_path / "字幕.mkv"
    _mux(sample_video, movie, "srt", [("eng", "English", EN)])
    data = {"local_path": str(movie)}
    with TestClient(client.app, client=("127.0.0.1", 33003)) as local:
        report = local.post("/api/v1/subtitle-tracks", data=data).json()
        stream = report["tracks"][0]["index"]
        jid = local.post("/api/v1/jobs", data={**data, "subtitle_stream": stream}).json()["job_id"]
        path = f"/api/v1/jobs/{jid}"
        assert client.post(path + "/reconnect", data=data).status_code == 403
        answer = local.post(path + "/reconnect", data=data)
        assert answer.json()["media_ok"] and answer.json()["job"]["job_id"] == jid
        assert "media_path" not in answer.text and "local_path" not in answer.text
        assert not local.post(path + "/reconnect", data={"local_path": str(sample_video)}).json()["media_ok"]
        db.update_job(jid, status="failed")
        assert client.post(path + "/retry").status_code == 403
        db.update_job(jid, subtitle_fingerprint="changed")
        assert local.post(path + "/retry").status_code == 409
        db.update_job(jid, subtitle_fingerprint=report["fingerprint"])
        retried = local.post(path + "/retry")
        assert retried.status_code == 202 and retried.json()["subtitle_stream"] == stream
        db.update_job(jid, status="done")
        movie.unlink()
        offline = local.post(path + "/reconnect", data=data).json()
        assert not offline["media_ok"] and offline["job"]["status"] == "done"


def test_retry_preserves_audio_choice_and_rechecks_track(make_client, sample_video):
    client = make_client(START_WORKER="false")
    db = client.app.state.db
    with TestClient(client.app, client=("127.0.0.1", 33003)) as local:
        data = {"local_path": str(sample_video)}
        report = local.post("/api/v1/subtitle-tracks", data=data).json()
        stream = report["audio_tracks"][0]["index"]
        result = local.post("/api/v1/jobs", data={**data, "audio_stream": stream, "spoken_language": "ja"})
        jid = result.json()["job_id"]
        path = f"/api/v1/jobs/{jid}/retry"
        db.update_job(jid, status="failed", audio_fingerprint="changed")
        assert local.post(path).status_code == 409
        db.update_job(jid, audio_fingerprint=report["fingerprint"])
        result = local.post(path)
        assert result.status_code == 202
        assert result.json()["audio_stream"] == stream
        assert result.json()["audio_track_count"] == len(report["audio_tracks"])
        assert result.json()["requested_spoken_language"] == "ja"
