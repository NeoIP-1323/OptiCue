"""Exercise the same offline sample used in the course demonstration."""
from unittest.mock import Mock

from conftest import wait_done
from tools.demo_media import create_sample


def test_demo_runs_without_model_or_audio(make_client, tmp_path, monkeypatch):
    sample = tmp_path / "sample.mp4"
    create_sample(sample)
    api = make_client()
    pipe = api.app.state.pipeline
    for obj, method in [(pipe.speech, "transcribe"), (pipe.llm, "chat")]:
        monkeypatch.setattr(obj, method, Mock(side_effect=AssertionError("No AI needed")))
    response = api.post("/api/v1/subtitle-tracks", files={"file": (sample.name, sample.read_bytes())})
    info = response.raise_for_status().json()
    assert [track["language"] for track in info["tracks"]] == ["en", "zh-Hans"]
    result = api.post("/api/v1/jobs", data={
        "upload_token": info["upload_token"], "subtitle_fingerprint": info["fingerprint"],
        "subtitle_stream": info["tracks"][1]["index"], "target_language": "zh-Hant",
        "review_mode": "off", "research_enabled": "false",
    })
    job = wait_done(api, result.raise_for_status().json()["job_id"])
    assert job["status"] == "done" and job["percent"] == 100
    assert job["planned_stages"] == ["reading-subtitles", "converting-script"]
    original = api.get(job["downloads"]["original_srt"]).text
    assert "车站见" in original and original.count("-->") == 4
    for key in ("translated_srt", "translated_vtt"):
        body = api.get(job["downloads"][key]).text
        assert "車站見" in body and body.count("-->") == 4
    pipe.speech.transcribe.assert_not_called()
    pipe.llm.chat.assert_not_called()
