import subprocess
import wave
from unittest.mock import Mock

import pytest

from app import audio, dialogue


def test_detector_uses_sustained_voice_and_clamps_edges():
    scores = [0.8] * 6 + [0.02] * 9 + [0.32] * 12 + [0.0] * 12 + [0.95] + [0.0] * 15 + [0.8] * 6
    regions = dialogue._regions(scores, 0.032, len(scores) * 0.032)
    assert len(regions) == 2
    assert regions[0] == pytest.approx((0.0, 0.292))
    assert regions[-1][1] == pytest.approx(len(scores) * 0.032)
    assert dialogue._regions([0.28, 0.47, 0.63, 0.27, 0.23, 0.25], 0.032, 0.19) == [(0.0, 0.19)]
    with pytest.raises(ValueError):
        dialogue._regions([float("nan")], 0.032, 0.032)


def test_detector_resets_between_streams_and_can_be_absent(tmp_path, monkeypatch):
    path = tmp_path / "short.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(b"\0\0" * 3050)
    fake = Mock(window_size_samples=512)
    fake.process.return_value = 0.85
    monkeypatch.setattr(dialogue, "_detector", lambda: fake)
    progress = []
    assert dialogue.speech_regions(path, progress=progress.append) == [(0, 3050 / 16000)]
    assert progress[0] == pytest.approx(512 / 3050)
    assert progress == sorted(progress) and progress[-1] < 1
    assert fake.process.call_count == 6
    assert len(fake.process.call_args.args[0]) == 512
    fake.process.return_value = 0.01
    assert dialogue.speech_regions(path) == []
    assert fake.reset.call_count == 2
    monkeypatch.setattr(dialogue, "_detector", lambda: None)
    assert dialogue.speech_regions(path) is None


@pytest.mark.parametrize("enabled,available", [(False, True), (True, True), (True, False)])
def test_one_preprocessing_scan_before_recognition(make_client, sample_video, monkeypatch, enabled, available):
    from app.speech import HttpSpeechClient

    client = make_client(START_WORKER="false")
    pipeline = client.app.state.pipeline
    http = HttpSpeechClient("http://speech.invalid")
    pipeline.speech = http
    events = []
    response = client.post("/api/v1/jobs", files={"file": ("speech.mp4", sample_video.read_bytes())},
                           data={"audio_preprocessing": str(enabled).lower(), "research_enabled": "false",
                                 "review_mode": "off"})
    job_id = response.json()["job_id"]

    def scan(path, progress):
        events.append("scan")
        assert path.name == "audio.wav" and path.is_file()
        progress(0.5)
        job = pipeline.db.get_job(job_id)
        assert job["stage"] == "preprocessing" and "50%" in job["stage_detail"]
        return [(0.1, 1)] if available else None

    def recognize(wav, language):
        events.append("recognize")
        assert pipeline.db.get_job(job_id)["stage"] == "transcribing"
        return {"words": [{"text": "Hello", "start": 0.1, "end": 1}]}

    monkeypatch.setattr("app.pipeline.speech_regions", scan)
    monkeypatch.setattr("app.speech._has_gap", lambda *_: True)
    monkeypatch.setattr("app.speech._detect_regions", lambda *_: pytest.fail("Rescanned a chunk"))
    monkeypatch.setattr(http, "health", lambda: {"model": "asr", "aligner": "timing"})
    monkeypatch.setattr(http, "_post_chunk", recognize)
    monkeypatch.setattr(http, "release", lambda: True)
    pipeline.run_job(job_id)
    result = client.get(f"/api/v1/jobs/{job_id}").json()
    assert result["status"] == "done", result["error"]
    assert events == (["scan", "recognize"] if enabled else ["recognize"])
    assert ("preprocessing" in result["quality"]["stage_seconds"]) == enabled
    if enabled:
        assert result["speech_info"]["voice_detection"] == ("complete" if available else "unavailable")
    assert not (pipeline.settings.data_dir / "jobs" / job_id / "recovery").exists()


def test_only_unambiguous_voiced_surround_uses_dialogue_mix(tmp_path, monkeypatch):
    movie = tmp_path / "sample.mkv"
    stream = {"codec_type": "audio", "index": 3, "channel_layout": "5.1(side)"}
    stereo = {"codec_type": "audio", "index": 1, "channel_layout": "stereo"}
    info = {"streams": [stereo, stream]}
    runner = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(audio, "_run", runner)
    scan = Mock(return_value=[])
    monkeypatch.setattr(dialogue, "speech_regions", scan)
    assert audio._dialogue_mix(movie, info, 60, tmp_path) == []
    assert audio._dialogue_mix(movie, {"streams": [stereo]}, 60, tmp_path) == []
    runner.assert_not_called()
    stream["disposition"] = {"default": 1}
    assert audio._dialogue_mix(movie, info, 60, tmp_path) == []
    assert scan.call_count == 3
    scan.return_value = [(1.1, 3.8)]
    params = audio._dialogue_mix(movie, info, 60, tmp_path)
    assert params[:3] == ["-map", "0:3", "-af"]
    assert all(c in params[-1] for c in ("FC", "FL", "FR"))
    assert not list(tmp_path.iterdir())


def test_mix_failure_falls_back_to_standard_pcm(tmp_path, monkeypatch):
    monkeypatch.setattr(audio.shutil, "which", lambda s: s)
    monkeypatch.setattr(audio, "probe", lambda p: {"format": {"duration": 70.0}})
    mix = ["-map", "0:2", "-af", "pan=mono|c0=FC"]
    monkeypatch.setattr(audio, "_dialogue_mix", lambda *args: mix)
    convert = Mock(side_effect=[audio.AudioError("filter failed"), None])
    monkeypatch.setattr(audio, "_extract_pcm", convert)
    details = {}
    updates = []
    audio.extract_audio(tmp_path / "a.mkv", tmp_path / "a.wav", updates.append, metadata=details)
    assert [call.args[-1] for call in convert.call_args_list] == [mix, []]
    assert "audio_mix" not in details and updates == [1.0]
