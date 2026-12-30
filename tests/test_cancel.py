"""Stop generation without real models, external services, or personal media."""
import asyncio
import io
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient

from app import audio, cancellation, embedded, llm
from app.lookup import WikipediaLookup
from app.pipeline import Worker
from app.speech import HttpSpeechClient
from conftest import upload, wait_done
from speech_server import cohere_server
from test_api import WORDS


def test_queued_stop_is_local_idempotent_and_survives_recovery(make_client, sample_video):
    client = make_client(START_WORKER="false")
    assert client.get("/api/v1/health").json()["job_cancellation"]
    assert client.post("/api/v1/jobs/missing/cancel").status_code == 404
    jid = upload(client, sample_video).json()["job_id"]
    route = f"/api/v1/jobs/{jid}"
    db = client.app.state.db
    db.update_job(jid, media_is_local=1)
    source = Path(db.get_job(jid)["media_path"])
    assert client.post(route + "/cancel").status_code == 403
    assert db.queued_jobs() == [jid]
    desktop = TestClient(client.app, client=("127.0.0.1", 1234))
    response = desktop.post(route + "/cancel")
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == result["stage"] == "cancelled"
    assert result["stage_label"] == "Stopped" and result["percent"] == 0
    assert result["can_retry"] and not any(result["downloads"].values())
    assert "media_path" not in result and not result["error"]
    assert desktop.post(route + "/cancel").json() == result
    assert client.post(route + "/retry").status_code == 403
    assert client.get(route + "/subtitles").status_code == 409
    # Stale queue entries and late progress writes cannot revive a stopped job.
    client.app.state.pipeline.run_job(jid)
    db.update_job(jid, status="running", percent=44)
    assert client.get(route).json() == result
    assert not db.queued_jobs() and not db.unfinished_running()
    assert source.read_bytes() == sample_video.read_bytes()
    prior = db.get_job(jid)
    resumed = desktop.post(route + "/retry")
    assert resumed.status_code == 202 and resumed.json()["status"] == "queued"
    assert db.queued_jobs() == [jid] and not resumed.json()["can_retry"]
    # A delayed Stop or Resume for the old attempt must not affect a new one.
    assert db.cancel_job(jid, prior["attempt_at"])["status"] == "queued"
    assert desktop.post(route + "/cancel").json()["can_retry"]
    assert db.retry_job(prior) is None
    assert db.get_job(jid)["status"] == "cancelled"
    source.write_bytes(b"changed")
    assert desktop.post(route + "/retry").status_code == 409
    assert not db.queued_jobs()


def test_stop_preserves_partial_speech_across_restart_and_fresh_start_is_independent(
    make_client, sample_video, monkeypatch
):
    from app.main import create_app

    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    address = ("127.0.0.1", 1234)
    desktop = TestClient(client.app, client=address)
    speech = HttpSpeechClient("http://speech.invalid", chunk_seconds=2)
    monkeypatch.setattr("app.speech.plan_chunks", lambda *a, **kw: [(0, 2), (2, 4)])
    speech.health = lambda: {"model": "test-model", "aligner": "test-aligner"}
    speech.release = lambda: True
    calls = []
    started = threading.Event()

    def recognize(piece, language):
        calls.append(piece.name)
        if len(calls) == 2:
            started.set()
            cancellation.sleep(10)
        text = "Hello." if piece.name == "chunk_0000.wav" else "Goodbye."
        return {"language": "English", "words": [{"text": text, "start": 0.1, "end": 1.5}]}

    speech._post_chunk = recognize
    pipe.speech = speech
    options = dict(local_path=str(sample_video), spoken_language="en", target_language="none",
                   audio_preprocessing="false", review_mode="off", research_enabled="false")
    jid = desktop.post("/api/v1/jobs", data=options).json()["job_id"]
    route = f"/api/v1/jobs/{jid}"
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(pipe.run_job, jid)
        assert started.wait(5)
        stopped = desktop.post(route + "/cancel").json()
        future.result(timeout=3)
    assert stopped["can_retry"] and stopped["speech_info"]["completed_chunks"] == 1
    assert 0 < stopped["percent"] < 100
    folder = pipe.settings.data_dir / "jobs" / jid
    assert (folder / "audio.wav").is_file()
    assert (folder / "recovery" / "audio.json").is_file()
    assert (folder / "speech-checkpoints" / "chunk_0000.json").is_file()
    assert not (folder / "speech-checkpoints" / "chunk_0001.json").exists()

    restarted = create_app(replace(pipe.settings, start_worker=True))
    restarted.state.pipeline.speech = speech
    with TestClient(restarted, client=address) as local:
        saved = local.post(route + "/reconnect", data={"local_path": str(sample_video)}).json()
        assert saved["media_ok"] and saved["job"] == stopped
        resumed = local.post(route + "/retry", data={"review_mode": "full", "target_language": "ja"})
        assert resumed.status_code == 202
        assert resumed.json()["percent"] == stopped["percent"]
        done = wait_done(local, jid, timeout=10)
        assert done["status"] == "done", done["error"]
        assert all(pct >= stopped["percent"] for _, pct in done["_seen"])
        assert done["review_mode"] == "off" and done["target_language"] == "none"
        assert done["quality"]["checkpoints_reused"] >= 1
        assert done["speech_info"]["reused_chunks"] == 1
        assert calls == ["chunk_0000.wav", "chunk_0001.wav", "chunk_0001.wav"]
        fresh_id = local.post("/api/v1/jobs", data=options).json()["job_id"]
        fresh = wait_done(local, fresh_id, timeout=10)
        assert fresh_id != jid and fresh["status"] == "done"
        assert fresh["speech_info"]["reused_chunks"] == 0
        assert calls[-2:] == ["chunk_0000.wav", "chunk_0001.wav"]
        assert local.get(done["downloads"]["original_srt"]).status_code == 200


def test_resume_waits_for_previous_attempt_then_allows_another_stop(make_client, sample_video, monkeypatch):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    jid = upload(client, sample_video).json()["job_id"]
    route = f"/api/v1/jobs/{jid}"
    active = threading.Event()
    draining = threading.Event()
    release = threading.Event()
    waiting = threading.Event()
    wait_for = pipe._active_lock.wait_for

    def observe_wait(*args, **kwargs):
        waiting.set()
        return wait_for(*args, **kwargs)

    def delayed_cleanup(job):
        active.set()
        try:
            cancellation.sleep(10)
        finally:
            draining.set()
            assert release.wait(5)
            assert not pipe.db.update_job(jid, status="running", percent=99)

    monkeypatch.setattr(pipe, "_transcribe", delayed_cleanup)
    monkeypatch.setattr(pipe._active_lock, "wait_for", observe_wait)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(pipe.run_job, jid)
        assert active.wait(5)
        assert client.post(route + "/cancel").json()["status"] == "cancelled"
        assert draining.wait(3)
        retries = [pool.submit(client.post, route + "/retry") for _ in range(2)]
        assert waiting.wait(3)
        assert pipe.db.get_job(jid)["status"] == "cancelled"
        release.set()
        first.result(timeout=3)
        assert sorted(f.result(timeout=3).status_code for f in retries) == [202, 409]
        assert pipe.db.queued_jobs() == [jid]
        active.clear()
        second = pool.submit(pipe.run_job, jid)
        assert active.wait(5)
        assert client.post(route + "/cancel").json()["can_retry"]
        second.result(timeout=3)
    assert pipe.db.get_job(jid)["status"] == "cancelled"


def test_stop_during_stalled_extraction_reaps_child_and_runs_next_job(make_client, sample_video, monkeypatch):
    client = make_client({"speech": {"language": "English", "words": WORDS}})
    popen = subprocess.Popen
    started = threading.Event()
    children = []

    def hang_first_extraction(args, **kwargs):
        if "-progress" in args and not children:
            child = popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            children.append(child)
            started.set()
            return child
        return popen(args, **kwargs)

    monkeypatch.setattr(audio.subprocess, "Popen", hang_first_extraction)
    first = upload(client, sample_video).json()["job_id"]
    assert started.wait(5)
    try:
        second = upload(client, sample_video).json()["job_id"]
        assert client.get(f"/api/v1/jobs/{second}").json()["status"] == "queued"
        assert client.post(f"/api/v1/jobs/{first}/cancel").json()["status"] == "cancelled"
        children[0].wait(timeout=3)
        finished = wait_done(client, second, timeout=10)
        assert finished["status"] == "done", finished
        assert client.get(f"/api/v1/jobs/{first}").json()["status"] == "cancelled"
        # The result won this race. A late stop must not remove completed output.
        assert client.post(f"/api/v1/jobs/{second}/cancel").status_code == 409
        assert client.get(finished["downloads"]["original_srt"]).status_code == 200
    finally:
        if children[0].poll() is None:
            children[0].kill()
            children[0].wait()


@pytest.mark.parametrize("operation", ["probe", "subtitle"])
def test_blocking_media_reads_are_interruptible(operation, monkeypatch):
    signal = cancellation.StopSignal()
    started = threading.Event()
    original = subprocess.Popen
    children = []

    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        started.set()
        return child

    def run():
        with cancellation.running(signal):
            cmd = [sys.executable, "-c", "import time; time.sleep(10)"]
            if operation == "probe":
                audio._run(cmd)
            else:
                embedded._read(cmd, 500, 15)

    monkeypatch.setattr(audio.subprocess, "Popen", spawn)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run)
        assert started.wait(5)
        signal.stop()
        with pytest.raises(cancellation.GenerationCancelled):
            future.result(timeout=3)
        assert children[0].poll() is not None


@pytest.mark.parametrize("operation", ["speech", "model", "research", "release", "backoff"])
def test_stop_interrupts_active_request_without_retry(make_client, sample_video, operation, monkeypatch):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    jid = upload(client, sample_video).json()["job_id"]
    started = threading.Event()
    calls = []

    async def blocked(self, method, url, **kwargs):
        calls.append((method, url))
        if operation == "backoff":
            return httpx.Response(503, headers={"retry-after": "5"})
        started.set()
        await asyncio.sleep(8)

    def request(job):
        pipe._set_stage(jid, "transcribing", 0.45)
        if operation == "speech":
            HttpSpeechClient("http://speech.invalid")._post_chunk(sample_video)
        elif operation == "research":
            WikipediaLookup()._get("https://research.invalid", {})
        elif operation == "release":
            HttpSpeechClient("http://speech.invalid").release()
        else:
            llm._post_model("http://model.invalid", json={})

    monkeypatch.setattr(pipe, "_transcribe", request)
    monkeypatch.setattr(httpx.AsyncClient, "request", blocked)
    if operation == "backoff":
        sleep = cancellation.sleep

        def delay(seconds):
            started.set()
            sleep(seconds)

        monkeypatch.setattr(cancellation, "sleep", delay)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(pipe.run_job, jid)
        assert started.wait(5)
        path = f"/api/v1/jobs/{jid}"
        stopped = client.post(path + "/cancel").json()
        assert stopped["status"] == "cancelled" and 0 < stopped["percent"] < 100
        future.result(timeout=3)
    assert len(calls) == 1
    assert client.get(path).json() == stopped
    assert not pipe.db.get_monitor()


def test_stop_wins_over_late_completion(make_client, sample_video, monkeypatch):
    client = make_client({"speech": {"language": "English", "words": WORDS}}, START_WORKER="false")
    pipe = client.app.state.pipeline
    jid = upload(client, sample_video).json()["job_id"]
    update = pipe.db.update_job
    at_commit = threading.Event()
    resume = threading.Event()

    def before_commit(job_id, **fields):
        if fields.get("status") == "done":
            at_commit.set()
            assert resume.wait(5)
        return update(job_id, **fields)

    monkeypatch.setattr(pipe.db, "update_job", before_commit)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(pipe.run_job, jid)
        assert at_commit.wait(5)
        prior_checks = pipe.db.get_monitor()
        stopped = client.post(f"/api/v1/jobs/{jid}/cancel").json()
        resume.set()
        future.result(timeout=3)
    assert stopped["status"] == "cancelled" and stopped["percent"] < 100
    assert client.get(f"/api/v1/jobs/{jid}").json() == stopped
    assert pipe.db.get_monitor() == prior_checks


def test_shutdown_interrupts_work_but_preserves_recovery(make_client, sample_video, monkeypatch):
    client = make_client({"speech": {"language": "English", "words": WORDS}})
    pipe = client.app.state.pipeline
    worker = client.app.state.worker
    started = threading.Event()

    def transcribe(*args, **kwargs):
        started.set()
        cancellation.sleep(10)

    with monkeypatch.context() as m:
        m.setattr(pipe.speech, "transcribe", transcribe)
        jid = upload(client, sample_video).json()["job_id"]
        assert started.wait(5)
        worker.stop()
    assert not worker.thread.is_alive()
    assert pipe.db.unfinished_running() == [jid]
    replacement = Worker(pipe, pipe.db)
    replacement.start()
    try:
        result = wait_done(client, jid, timeout=10)
        assert result["status"] == "done"
        assert result["quality"]["checkpoints_reused"] > 0
    finally:
        replacement.stop()


def test_normal_generation_preserves_speech_multipart_and_model_json(monkeypatch, tmp_path):
    wav = tmp_path / "chunk.wav"
    wav.write_bytes(b"dummy-wave")

    async def handle(request):
        body = await request.aread()
        if request.url.path == "/transcribe":
            assert b"dummy-wave" in body and b"English" in body
            return httpx.Response(200, json={"text": "hello"})
        assert request.url.path == "/api/chat" and b"hello" in body
        return httpx.Response(200, json={"message": {"content": "hello"}})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(handle)))
    with cancellation.running(cancellation.StopSignal()):
        speech = HttpSpeechClient("http://speech.invalid")._post_chunk(wav, "English")
        assert speech == {"text": "hello"}
        assert llm._post_model("http://model.invalid/api/chat", json=speech).status_code == 200


def test_disconnect_stops_cohere_decode_before_alignment(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", MagicMock())
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(StoppingCriteria=object, StoppingCriteriaList=list))
    processor, model = MagicMock(), MagicMock()
    processor.apply_transcription_request.return_value.to.return_value = {}
    monkeypatch.setattr(cohere_server, "_load", lambda: (processor, model))
    decoding = threading.Event()

    def generate(*, stopping_criteria, **kwargs):
        should_stop = stopping_criteria[0]
        assert not should_stop(None, None)
        decoding.set()
        deadline = time.monotonic() + 3
        while not should_stop(None, None):
            assert time.monotonic() < deadline
            time.sleep(0.01)

    async def disconnect():
        assert await asyncio.to_thread(decoding.wait, 3)
        return {"type": "http.disconnect"}

    model.generate.side_effect = generate
    audio_file = UploadFile(file=io.BytesIO(b"test"), filename="clip.wav")
    result = asyncio.run(cohere_server.transcribe(SimpleNamespace(receive=disconnect), audio_file, "en"))
    assert result is None
    model.generate.assert_called_once()
    processor.decode.assert_not_called()
    processor.align_word_timestamps.assert_not_called()
