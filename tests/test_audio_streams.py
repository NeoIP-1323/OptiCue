"""Isolated, local media and test-double checks for stream choice, hints and bounded extraction."""
import subprocess
import sys
import wave
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app import audio, embedded
from app.speech import HttpSpeechClient, speech_hints


@pytest.fixture
def multi_audio(tmp_path, sample_video):
    # The default track is a tone. The original language is a distinct, silent stream.
    path = tmp_path / "two tracks 音声.mkv"
    subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(sample_video),
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=4",
        "-map", "0:v", "-map", "0:a", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Director commentary",
        "-metadata:s:a:1", "language=jpn", "-metadata:s:a:1", "title=Original",
        "-disposition:a:0", "default+comment", "-disposition:a:1", "0", str(path),
    ], check=True, timeout=15, creationflags=audio._MEDIA_FLAGS)
    return path


def test_probe_offers_stream_details_and_preserves_unlabeled_audio(multi_audio):
    first, second = embedded.probe_subtitles(multi_audio)["audio_tracks"]
    assert first["default"] and first["language"] == "en" and first["title"] == "Director commentary"
    assert second["index"] == 2 and second["language"] == "ja" and second["language_name"] == "Japanese"
    assert second["title"] == "Original" and not second["default"] and second["channels"] == 1
    untitled = embedded._audio_track({"index": 0, "tags": {"handler_name": "SoundHandler"}})
    assert untitled["language"] is None and untitled["title"] is None
    assert embedded._audio_track({"index": 3, "disposition": {"comment": 1}})["commentary"]


@pytest.mark.parametrize("preprocess", [True, False])
def test_explicit_audio_choice_beats_default_and_survives_job_round_trip(make_client, multi_audio, preprocess):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    assert client.get("/api/v1/health").json()["audio_tracks"]
    inspected = client.post("/api/v1/subtitle-tracks", files={"file": ("movie.mkv", multi_audio.read_bytes())}).json()
    posted = client.post("/api/v1/jobs", data={
        "upload_token": inspected["upload_token"], "audio_stream": 2, "audio_fingerprint": inspected["fingerprint"],
        "audio_preprocessing": str(preprocess).lower(), "spoken_language": "auto",
        "review_mode": "off", "research_enabled": "false",
    })
    assert posted.status_code == 202, posted.text
    job_id = posted.json()["job_id"]
    pipe.run_job(job_id)
    job = client.get("/api/v1/jobs/" + job_id).json()
    assert job["status"] == "done", job["error"]
    assert job["audio_stream"] == job["speech_info"]["audio_stream"] == 2
    assert job["audio_position"] == 1 and job["audio_fingerprint"] == inspected["fingerprint"]
    assert job["requested_spoken_language"] == "auto"
    with wave.open(str(pipe.settings.data_dir / "jobs" / job_id / "audio.wav"), "rb") as wav:
        assert wav.getnframes() >= 64000 and not any(wav.readframes(wav.getnframes()))


def test_no_switch_to_other_audio_if_filter_fails(tmp_path, monkeypatch):
    convert = Mock(side_effect=[audio.AudioError("invalid mix"), None])
    monkeypatch.setattr(audio, "_extract_pcm", convert)
    info = {"duration": 10, "audio_tracks": [{"index": 3, "channel_layout": "5.1"}, {"index": 6}]}
    mix = ["-map", "0:3", "-af", "pan=mono|c0=FC"]

    def configure(_media, inventory, *_):
        assert [stream["index"] for stream in inventory["streams"]] == [3]
        return mix

    monkeypatch.setattr(audio, "_dialogue_mix", configure)
    audio.extract_audio(tmp_path / "a.mkv", tmp_path / "a.wav", audio_stream=3, inspected=info)
    assert [call.args[-1] for call in convert.call_args_list] == [mix, ["-map", "0:3"]]


def test_reject_conflicting_stale_invalid_and_replaced_streams(make_client, multi_audio):
    client = make_client(START_WORKER="false")
    with TestClient(client.app, client=("127.0.0.1", 33005)) as local:
        data = {"local_path": str(multi_audio)}
        info = local.post("/api/v1/subtitle-tracks", data=data).json()
        for form in [{"audio_stream": -1}, {"audio_stream": 0}, {"audio_stream": 99},
                     {"audio_stream": 1, "audio_fingerprint": "old"}, {"audio_fingerprint": "old"},
                     {"audio_stream": 1, "subtitle_stream": 2}]:
            assert local.post("/api/v1/jobs", data={**data, **form}).status_code == 422
        jid = local.post("/api/v1/jobs", data={
            **data, "audio_stream": 2, "audio_fingerprint": info["fingerprint"],
        }).json()["job_id"]
        with multi_audio.open("ab") as fh:
            fh.write(b"\x00")
        client.app.state.pipeline.run_job(jid)
        job = local.get("/api/v1/jobs/" + jid).json()
        assert job["status"] == "failed" and "changed" in job["error"]


def test_language_endpoint_and_adapter_agree_without_loading_model(make_client, monkeypatch):
    from speech_server.cohere_server import health
    monkeypatch.setattr(HttpSpeechClient, "health", lambda self, **kwargs: health())
    client = make_client(SPEECH_BACKEND="http", START_WORKER="false")
    info = client.get("/api/v1/languages").json()
    assert {"ja", "en", "zh-Hans", "zh-Hant", "zh"} <= set(info["speech_hints"])
    assert "yue" not in info["speech_hints"] and any(l["code"] == "yue" for l in info["languages"])
    assert speech_hints({"reachable": False}) is None


@pytest.mark.parametrize("new_server", [True, False])
def test_unusable_hint_is_never_treated_as_detected_language(tmp_path, monkeypatch, new_server):
    wav = tmp_path / "audio.wav"
    with wave.open(str(wav), "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", ""))
        wf.writeframes(b"\0\0" * 16000)
    client = HttpSpeechClient("http://speech.invalid", language="Cantonese")
    monkeypatch.setattr(client, "health", lambda: {"speech_hints": ["en", "ja"]} if new_server else {})
    send = Mock(return_value={"text": "test", "language_source": "unknown", "language": None,
                              "words": [{"text": "test", "start": 0, "end": 1}]})
    monkeypatch.setattr(client, "_post_chunk", send)
    result = client.transcribe(wav, tmp_path, audio_preprocessing=False)
    assert send.call_args.args[-1] == (None if new_server else "Cantonese")
    assert result["hint_ignored"] and result["language_source"] == "unknown" and result["language"] is None
    assert len(result["warnings"]) == 1


def test_ignored_hint_cannot_skip_needed_translation(make_client, sample_video, monkeypatch):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    monkeypatch.setattr(pipe.speech, "transcribe", lambda *args, **kwargs: {
        "language": None, "language_source": "unknown", "hint_ignored": True,
        "words": [{"text": "hello", "start": 0, "end": 1}],
    })
    response = client.post("/api/v1/jobs", files={"file": ("test.mp4", sample_video.read_bytes())}, data={
        "spoken_language": "yue", "target_language": "yue", "research_enabled": "false",
        "review_mode": "off", "audio_preprocessing": "false",
    })
    jid = response.json()["job_id"]
    pipe.run_job(jid)
    job = client.get("/api/v1/jobs/" + jid).json()
    assert job["status"] == "done", job["error"]
    assert job["speech_info"]["hint_ignored"] and job["translation_made"]


def _fake_process(monkeypatch, source):
    popen = subprocess.Popen
    children = []

    def launch(cmd, **kwargs):
        assert "-progress" in cmd
        child = popen([sys.executable, "-B", "-c", source], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(audio.subprocess, "Popen", launch)
    return children


def test_decoder_error_stream_never_blocks_progress_or_grows_unbounded(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "_STALL_SECONDS", 5)
    children = _fake_process(monkeypatch, """
import sys
sys.stderr.write('x' * 2_000_000 + 'decoder issue')
print('out_time_us=10000', flush=True)
sys.exit(1)
""")
    with pytest.raises(audio.AudioError, match="decoder issue") as error:
        audio._extract_pcm(tmp_path / "bad.mkv", tmp_path / "out.wav", None, 0, [])
    assert len(str(error.value)) < 600 and children[0].poll() == 1


def test_repeated_progress_is_not_actual_movement_and_stall_reaps_child(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "_STALL_SECONDS", 0.25)
    children = _fake_process(monkeypatch, """
import time
for _ in range(100):
    print("out_time_us=10000", flush=True)
    time.sleep(0.05)
""")
    with pytest.raises(audio.AudioStall, match="stopped advancing"):
        audio._extract_pcm(tmp_path / "bad.mkv", tmp_path / "out.wav", None, 0, [])
    assert children[0].poll() is not None and children[0].stderr.closed and children[0].stdout.closed
