"""Offline checks for the audio reader, speech transport, timing and interruption recovery."""

import json
import math
import shutil
import subprocess
import wave

import httpx
import pytest

from app import audio
from app.speech import HttpSpeechClient, SpeechError
from app.speech_chunks import stitch, timed_words
from speech_server.cohere_server import _restore_dropped_characters


def write_wav(path, parts, rate=16000):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        for duration, level in parts:
            out.writeframes(level.to_bytes(2, byteorder="little", signed=True) * round(duration * rate))
    return path


def stub_client(monkeypatch, *, seconds=60):
    client = HttpSpeechClient("http://speech.invalid", chunk_seconds=seconds)
    monkeypatch.setattr(client, "health", lambda: {"model": "test-model", "aligner": "test-aligner"})
    return client


def token(text, start, end):
    return {"text": text, "start": start, "end": end, "timing": "measured"}


def test_probe_avoids_system_code_page_and_full_path(monkeypatch, tmp_path):
    def run(cmd, **kwargs):
        assert kwargs["encoding"] == "utf-8" and kwargs["errors"] == "replace"
        assert "filename" not in cmd[cmd.index("-show_entries") + 1]
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"format": {"duration": "1.23"}}))

    monkeypatch.setattr(audio.subprocess, "run", run)
    assert audio.probe(tmp_path / "映像：試験.mp4")["format"]["duration"] == "1.23"


def test_extraction_reads_display_and_falls_back_to_wav(tmp_path, sample_video, monkeypatch):
    media = tmp_path / "示例：電影：影片.mp4"
    shutil.copyfile(sample_video, media)
    info = {}
    out = audio.extract_audio(media, tmp_path / "音訊.wav", metadata=info)
    assert info["duration_source"] == "container" and info["duration"] == pytest.approx(4.0, abs=0.05)
    assert (info["width"], info["height"]) == (160, 120)
    monkeypatch.setattr(audio, "probe", lambda _: {"format": {"duration": "NaN"}})
    fallback = {}
    audio.extract_audio(media, out, metadata=fallback)
    assert fallback == {"duration": audio.wav_duration(out), "duration_source": "wav"}


def test_orientation_and_album_art():
    cover = {"codec_type": "video", "disposition": {"attached_pic": 1}, "width": 512, "height": 512}
    picture = {"codec_type": "video", "width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]}
    assert audio._video_dimensions({"streams": [cover]}) == {}
    assert audio._video_dimensions({"streams": [cover, picture]}) == {"width": 1080, "height": 1920}


def test_ninety_minute_timeline_never_reads_full_media(tmp_path, monkeypatch):
    # Synthetic low-rate speech-free timeline to test traversal and memory, not ASR accuracy.
    wav = write_wav(tmp_path / "long.wav", [(90 * 60, 0)], rate=100)
    read = wave.Wave_read.readframes

    def bounded(self, frames):
        assert 0 < frames <= self.getframerate()
        return read(self, frames)

    monkeypatch.setattr(wave.Wave_read, "readframes", bounded)
    weak = set()
    chunks = audio.plan_chunks(wav, 60, weak_boundaries=weak)
    assert len(chunks) == 90 and not weak
    assert chunks[0][0] == 0 and chunks[-1][1] == 5400
    assert all(first[1] == second[0] for first, second in zip(chunks, chunks[1:]))
    assert audio.speech_segments(wav) == [(0, 5400)]
    for invalid in (-1, 0, math.nan, math.inf):
        with pytest.raises(audio.AudioError):
            audio.plan_chunks(wav, invalid)


def test_punctuation_elsewhere_does_not_disable_local_silences(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "dialogue.wav", [(1, 100), (1, 0), (1, 100)])
    client = stub_client(monkeypatch)
    words = [token("Once.", 0.1, 0.4), token("more", 0.5, 0.9), token("later", 2.1, 2.4)]
    monkeypatch.setattr(client, "_post_chunk", lambda *_: {"words": words})
    result = client.transcribe(wav, tmp_path)
    assert [w["segment"] for w in result["words"]] == [0, 0, 1]
    assert result["words"][-1]["segment_start"] == 2.1


def test_weak_seam_combines_duplicate_speech_but_preserves_repetition():
    words = [token("again", 0.25, 0.50), token("again", 0.55, 0.98)]
    assert not stitch(words, [token("Again", 0.56, 1.01), token("again", 1.1, 1.4)], 1)
    assert len(words) == 3 and words[-1]["start"] == 1.1
    assert [w["text"].lower() for w in words] == ["again"] * 3
    clipped = [token("rep", 0.7, 1)]
    assert not stitch(clipped, [token("report", 0.7, 1.25)], 1)
    assert [w["text"] for w in clipped] == ["report"]


def test_repeated_speech_is_untouched_on_clean_cut():
    words = [token("again", 0, 1)]
    assert not stitch(words, [token("again", 1, 2)], 1)
    assert len(words) == 2


def test_local_recovery_uses_real_pause_and_caches_success(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "speech.wav", [(5, 2000), (1, 0), (5, 2000)])
    client = stub_client(monkeypatch)
    responses = iter(
        [
            [token("One morning. Another night.", 0.2, 10.8)],
            [token("One", 0.2, 0.8), token("morning.", 1, 4)],
            [token("Another", 0.6, 2), token("night.", 3, 5.3)],
        ]
    )
    calls = []

    def recognize(piece, language):
        calls.append((audio.wav_duration(piece), language))
        return {"words": next(responses)}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    updates = []

    def progress(fraction):
        assert fraction == 1

    progress.details = updates.append
    result = client.transcribe(wav, tmp_path, progress, language="English")
    assert [u["completed_chunks"] for u in updates] == [0, 1]
    assert [u["model"] for u in updates] == ["test-model", "test-model"]
    assert calls == [(11, "English"), (5.5, "English"), (5.5, "English")]
    assert [w["text"] for w in result["words"]] == ["One", "morning.", "Another", "night."]
    assert result["words"][2]["start"] == pytest.approx(6.1)
    assert result["speech_repairs"][0]["recovered"] and not result["warnings"]
    replay = client.transcribe(wav, tmp_path, language="English")
    assert replay["words"] == result["words"] and len(calls) == 3
    assert replay["speech_repairs"][0]["reused"] == 2


@pytest.mark.parametrize(
    "failure", ["unrelated", "loop", "missing", "estimated", "partial", "number", "unavailable"]
)
def test_untrusted_recuts_keep_original_with_warning(tmp_path, monkeypatch, failure):
    wav = write_wav(tmp_path / "speech.wav", [(8, 2000)])
    client = stub_client(monkeypatch)
    source = token("We have 15 short reports.", 0.3, 7.7)

    def recognize(piece, language):
        if piece == wav:
            return {"words": [source]}
        if failure == "unavailable":
            raise SpeechError("unavailable")
        return {
            "loop": {"words": [token("la" * 26, 0.3, 7.6)]},
            "unrelated": {"words": [token("Another", 0.3, 3), token("topic", 5, 7.5)]},
            "missing": {"words": []},
            "estimated": {"text": source["text"]},
            "partial": {"words": [token("We have 15", 0.3, 0.9), token("short reports", 1, 2)]},
            "number": {"words": [token("We have 17", 0.3, 3), token("short reports", 5, 7.5)]},
        }[failure]

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert [w["text"] for w in result["words"]] == [source["text"]]
    assert result["warnings"] and "extended word" in result["warnings"][0]
    assert not result["speech_repairs"][0]["recovered"]


@pytest.mark.parametrize("embedded", [False, True])
def test_decoder_loop_recovery_preserves_neighbours(tmp_path, monkeypatch, embedded):
    wav = write_wav(tmp_path / "speech.wav", [(7, 2000)])
    client = stub_client(monkeypatch)
    source = [token("First", 0.1, 0.8)]
    if embedded:
        source.append(token("stop." + "ha" * 60, 1, 1.4))
    else:
        source.extend(token("ha", 1 + n / 10, 1 + (n + 1) / 10) for n in range(60))

    def recognize(piece, language):
        if piece == wav:
            return {"words": source}
        return {"words": [token("new", 0.2, 1), token("speech", 4, 5)]}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert [w["text"] for w in result["words"]] == ["First"] + (["stop."] if embedded else []) + [
        "new",
        "speech",
    ]
    assert result["speech_repairs"][0]["recovered"]
    if embedded:
        assert result["words"][1]["timing"] == "restored"


def test_recovery_budget_limits_extra_recognition(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "speech.wav", [(50, 2000)])
    client = stub_client(monkeypatch)
    source = [token("An unusually long block", n * 5, n * 5 + 4.8) for n in range(10)]
    calls = []

    def recognize(piece, language):
        calls.append(piece)
        return {"words": source if piece == wav else []}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert len(calls) == 7 and len(result["warnings"]) == 10
    assert len(result["words"]) == 10


def test_resume_reuses_only_matching_valid_progress(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "speech.wav", [(2.75, 0)])
    client = stub_client(monkeypatch, seconds=1)
    calls = []

    def recognize(chunk, requested):
        calls.append((chunk.name, requested))
        if len(calls) == 3:
            raise SpeechError("temporarily unavailable")
        return {"words": [token("Hello", 0.1, 0.4)], "language": "English"}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    with pytest.raises(SpeechError, match="Chunk 3 of 3"):
        client.transcribe(wav, tmp_path)
    result = client.transcribe(wav, tmp_path)
    assert result["reused_chunks"] == 2 and len(calls) == 4
    assert [w["chunk"] for w in result["words"]] == [0, 1, 2]
    assert [w["start"] for w in result["words"]] == [0.1, 1.1, 2.1]
    assert result["language_source"] == "detected" and result["detected_language"] == "English"
    assert result["model"] == "test-model" and result["aligner"] == "test-aligner"
    assert all(requested is None for _, requested in calls)

    (tmp_path / "speech-checkpoints" / "chunk_0001.json").write_text("{", encoding="utf-8")
    assert client.transcribe(wav, tmp_path)["reused_chunks"] == 2
    assert client.transcribe(wav, tmp_path, language="German")["reused_chunks"] == 0
    monkeypatch.setattr(client, "health", lambda: {"model": "other", "aligner": "test-aligner"})
    assert client.transcribe(wav, tmp_path, language="German")["reused_chunks"] == 0
    write_wav(wav, [(2.75, 1)])
    assert client.transcribe(wav, tmp_path, language="German")["reused_chunks"] == 0
    monkeypatch.setattr(client, "health", lambda: {"reachable": False})
    assert client.transcribe(wav, tmp_path, language="German")["reused_chunks"] == 0


def test_language_and_estimate_provenance(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "speech.wav", [(1.0, 0)])
    client = stub_client(monkeypatch)
    monkeypatch.setattr(client, "_post_chunk", lambda *_: {"text": "昨日の話です"})
    result = client.transcribe(wav, tmp_path)
    assert result["language"] is None and result["detected_language"] is None
    assert result["inferred_language"] == "Japanese" and result["language_source"] == "inferred"
    assert all(w["timing"] == "estimated" for w in result["words"]) and result["warnings"]
    assert client.transcribe(wav, tmp_path)["reused_chunks"] == 0
    assert client.transcribe(wav, tmp_path, language="Japanese")["language_source"] == "requested"
    monkeypatch.setattr(client, "_post_chunk", lambda *_: {"text": "Un café"})
    assert client.transcribe(wav, tmp_path)["language_source"] == "unknown"


def test_missing_or_nonfinite_word_times_never_claim_exactness():
    with pytest.raises(ValueError):
        timed_words({"words": [token("bad", math.nan, 1)]}, 0, 0, 1)
    restored = timed_words({"text": "hello", "words": [token("bad", -1, -1)]}, 0, 0, 1)
    assert restored == [{"chunk": 0, "text": "hello", "start": 0.0, "end": 1.0, "timing": "estimated"}]


def test_cohere_restored_character_order_and_origin():
    original = [token("ac", 1, 2), token("def", 2, 3)]
    fixed = _restore_dropped_characters(original, "abc def.")
    assert fixed[0]["text"] == "abc" and fixed[0]["timing"] == "restored"
    assert fixed[1] == original[1] and original[0]["text"] == "ac"
    fixed = _restore_dropped_characters(original, "ab def.")
    assert fixed[0]["text"] == "ab" and fixed[0]["timing"] == "restored"


def test_speech_service_transient_failure_retries_once(tmp_path, monkeypatch):
    wav = write_wav(tmp_path / "speech.wav", [(1, 0)])
    client = stub_client(monkeypatch)
    responses = [
        httpx.Response(503, headers={"retry-after": "0"}),
        httpx.Response(200, json={"text": "okay"}),
    ]
    monkeypatch.setattr(httpx, "post", lambda *a, **k: responses.pop(0))
    assert client._post_chunk(wav) == {"text": "okay"} and not responses
    responses.append(httpx.Response(429, headers={"retry-after": "60"}))
    with pytest.raises(SpeechError, match="429"):
        client._post_chunk(wav)
