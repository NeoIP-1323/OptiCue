"""Offline replay of the recognizer's failure modes, independent of any movie or language."""

import wave

import pytest

from app import speech
from app.speech import HttpSpeechClient, SpeechError
from app.speech_chunks import loop_windows, suspect_spans, uncovered_speech, voice_supported


def word(text, start, end, timing="measured"):
    return dict(text=text, start=start, end=end, timing=timing)


def dense(text, offset=0):
    return [word(char, offset + i / 10, offset + (i + 1) / 10) for i, char in enumerate(text)]


@pytest.fixture
def client(monkeypatch):
    instance = HttpSpeechClient("http://speech.invalid")
    monkeypatch.setattr(instance, "health", lambda: {"model": "asr", "aligner": "timing"})
    monkeypatch.setattr(speech, "speech_regions", lambda piece: None)
    return instance


def audio(folder, duration):
    path = folder / "input.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(bytes(32000 * duration))
    return path


def test_preprocessing_off_keeps_timing_and_loop_safety_without_voice_scans_or_retries(
    tmp_path, client, monkeypatch
):
    wav = audio(tmp_path, 40)
    loop = "hi" * 70
    source = [word("Begin", 0, 0.7), word("Good" + loop + "day", 1, 2),
              word("Extendedword", 11, 16), word("End", 28, 29)]
    calls = []

    def recognize(piece, requested):
        calls.append(piece)
        return {"words": source}

    def forbidden(*args, **kwargs):
        pytest.fail("Optional speech work ran with preprocessing disabled")

    monkeypatch.setattr(client, "_post_chunk", recognize)
    monkeypatch.setattr(client, "_retry_window", forbidden)
    monkeypatch.setattr(speech, "speech_regions", forbidden)
    for expected_reuse in (0, 1):
        result = client.transcribe(wav, tmp_path, audio_preprocessing=False)
        assert result["reused_chunks"] == expected_reuse
        assert [w["text"] for w in result["words"]] == ["Begin", "Goodday", "Extendedword", "End"]
        assert result["raw_regions"][0][0]["text"] == source[1]["text"]
        assert result["warnings"]
        repair, = result["speech_repairs"]
        assert repair["requests"] == 0 and repair["suppressed_loop"]
    assert calls == [wav]


def test_preprocessing_off_skips_gap_scan_and_does_not_share_checkpoints(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 30)
    calls = []
    scans = []

    def recognize(piece, requested):
        calls.append(piece)
        return {"words": [word("Hello", 0.2, 0.5)]}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    monkeypatch.setattr(speech, "speech_regions", lambda path: scans.append(path) or [])
    client.transcribe(wav, tmp_path)
    assert scans == [wav]
    assert client.transcribe(wav, tmp_path, audio_preprocessing=False)["reused_chunks"] == 0
    assert scans == [wav] and calls == [wav, wav]


def test_collapsed_variants_removed_even_when_recognition_fails(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 30)
    loop = "ab" * 80 + "abbababa" + "b" * 100
    source = [word("Begin", 0, 0.7), *dense(loop, 1), word("End", 29, 30)]

    def recognize(piece, requested):
        if piece == wav:
            return {"words": source}
        raise SpeechError("offline")

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert [w["text"] for w in result["words"]] == ["Begin", "End"]
    assert "".join(w["text"] for w in result["raw_regions"][0]) == loop
    repair, = result["speech_repairs"]
    assert repair["suppressed_loop"] and not repair["recovered"]
    assert len(repair["unresolved"]) == repair["requests"] == 3
    assert repair["retry_issues"] == ["SpeechError"] * 3
    assert "check gaps" in result["warnings"][0]


def test_real_repetition_and_intervening_dialogue_survive():
    chant = [word("Sing!", i / 2, i / 2 + 0.3) for i in range(40)]
    assert not suspect_spans(chant)
    tokens = dense("xy" * 60 + "real" + "x" * 95)
    first, second = suspect_spans(tokens)
    assert first.decoder_loop and second.decoder_loop
    assert "".join(w["text"] for w in tokens[first.stop : second.first]) == "real"


@pytest.mark.parametrize("success", [True, False])
def test_dominant_loop_recuts_compressed_context_without_duplicate_dialogue(
    tmp_path, client, monkeypatch, success
):
    wav = audio(tmp_path, 20)
    source = dense("Open" + "ab" * 95 + "Close")
    responses = [
        source,
        [word("Open", 1.5, 2.5)] if success else [],
        [word("Close", 4, 4.5)] if success else [],
    ]
    monkeypatch.setattr(client, "_post_chunk", lambda *args: {"words": responses.pop(0)})
    result = client.transcribe(wav, tmp_path)
    assert "".join(w["text"] for w in result["words"]) == "OpenClose"
    assert len(result["raw_regions"][0]) == len(source)
    repair, = result["speech_repairs"]
    assert repair["collapsed_context"] and repair["recovered"] == success
    assert (repair["start"], repair["end"]) == (0, 20)
    if success:
        assert [w["start"] for w in result["words"]] == [1.5, 14]
    else:
        assert result["warnings"]


def test_pauses_guide_recuts_with_independent_validation_and_replay(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 30)
    monkeypatch.setattr(speech, "speech_regions", lambda piece: [(0, 9), (10, 17), (19, 29)])
    heard = [
        {"words": dense("abc" * 100)},
        {"words": [word("Try", 1, 1.4), word("this", 1.5, 1.9, "restored")]},
        {"words": dense("x" * 70)},
        {"words": [word("Later", 2, 2.5)]},
        {"words": [word("Middle", 2, 2.5)]},
    ]
    durations = []

    def recognize(piece, requested):
        durations.append(speech.wav_duration(piece))
        return heard.pop(0)

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert durations == [30, 9.5, 8.5, 12]
    assert [w["text"] for w in result["words"]] == ["Try", "this", "Later"]
    assert result["words"][1]["timing"] == "restored"
    assert result["words"][-1]["start"] == 20
    assert result["speech_repairs"][0]["unresolved"] == [(9.5, 18.0)]
    replay = client.transcribe(wav, tmp_path)
    assert durations == [30, 9.5, 8.5, 12, 8.5]
    assert [w["text"] for w in replay["words"]] == ["Try", "this", "Middle", "Later"]
    assert replay["speech_repairs"][0]["reused"] == 2
    assert replay["speech_repairs"][0]["recovered"]


def test_loop_attached_to_one_token_preserves_text_on_both_sides(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 2)
    raw = "Before, " + "la" * 90 + "mu" * 40 + "after."
    monkeypatch.setattr(client, "_post_chunk", lambda *args: {"words": [word(raw, 0, 1)]})
    result = client.transcribe(wav, tmp_path)
    assert result["raw_regions"][0][0]["text"] == raw
    assert result["words"][0]["text"] == "Before, after."
    assert result["words"][0]["timing"] == "restored"
    assert result["warnings"]


def test_paired_punctuation_loop_keeps_the_original_in_evidence(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 2)
    raw = "声" + "《》" * 60 + "》"
    source = [word(raw, 0.1, 0.5), word("Really?!", 0.8, 1.6)]
    monkeypatch.setattr(client, "_post_chunk", lambda *args: {"words": source})
    result = client.transcribe(wav, tmp_path)
    assert [w["text"] for w in result["words"]] == ["声…", "Really?!"]
    assert result["raw_regions"][0][0]["text"] == raw
    assert result["words"][0]["timing"] == "restored"


@pytest.mark.parametrize("preprocessed", [False, True])
def test_voice_inside_long_gap_is_recognized_on_absolute_timeline(tmp_path, client, monkeypatch, preprocessed):
    wav = audio(tmp_path, 20)
    client.chunk_seconds = 10
    if preprocessed:
        monkeypatch.setattr(speech, "speech_regions", lambda piece: pytest.fail("Rescanned a chunk"))
        # JSON checkpoint intervals are lists. Include a voice crossing the left seam.
        options = {"voice_intervals": [[0, 1], [3, 6], [8, 11], [13, 16], [18, 19]]}
    else:
        monkeypatch.setattr(speech, "speech_regions", lambda piece: [(0, 1), (3, 6), (8, 9)])
        options = {}
    responses = [
        [word("One", 0.5, 3), word("Two", 6.5, 9.8)],
        [word("Three", 0.4, 1), word("Five", 9, 9.5)],
        [word("Four", 0.35, 2)],
    ]
    monkeypatch.setattr(client, "_post_chunk", lambda *args: {"words": responses.pop(0)})
    result = client.transcribe(wav, tmp_path, **options)
    assert [w["text"] for w in result["words"]] == ["One", "Two", "Three", "Four", "Five"]
    assert result["words"][3]["start"] == pytest.approx(13)
    assert result["words"][3]["chunk"] == 1
    assert result["speech_repairs"][0]["reason"] == "unrecognized voice"
    assert not result["warnings"]
    replay = client.transcribe(wav, tmp_path, **options)
    assert replay["words"] == result["words"]
    assert replay["speech_repairs"][0]["reused"] == 1


def test_gap_recognition_needs_voice_and_does_not_run_on_boundary_noise():
    words = [word("Before", 0, 1), word("After", 20, 21)]
    assert not uncovered_speech(words, 0, 21, None)
    assert not uncovered_speech(words, 0, 21, [(0, 2), (7, 7.6), (17, 20)])
    assert len(loop_windows(0, 100, [], 6)) == 6
    assert loop_windows(0, 100, [], 0) == []


@pytest.mark.parametrize("speech_at", [6.0, 1.0, None])
def test_short_voice_in_empty_chunk_needs_a_measured_match_in_the_padded_recut(
    tmp_path, client, monkeypatch, speech_at
):
    wav = audio(tmp_path, 60)
    monkeypatch.setattr(speech, "speech_regions", lambda piece: [(30.1, 30.5)])
    durations = []

    def recognize(piece, requested):
        durations.append(speech.wav_duration(piece))
        if piece == wav:
            return {"words": []}
        if speech_at is None:
            return {"text": "Estimated"}
        return {"words": [word("Alex", speech_at, speech_at + 0.4)]}

    monkeypatch.setattr(client, "_post_chunk", recognize)
    result = client.transcribe(wav, tmp_path)
    assert durations == [60, 12.4]
    if speech_at == 6:
        assert result["words"][0]["start"] == pytest.approx(30.1)
        assert not result["warnings"]
    else:
        assert not result["words"]
        assert result["warnings"]


def test_speech_in_normal_gap_needs_corresponding_voice_activity(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 20)
    source = [word("Hello", 0.2, 1), word("Goodbye", 18, 19)]
    monkeypatch.setattr(speech, "speech_regions", lambda piece: [(4, 5.5)])
    responses = [source, [word("Unrelated", 0.0, 0.05)]]
    monkeypatch.setattr(client, "_post_chunk", lambda *args: {"words": responses.pop(0)})
    result = client.transcribe(wav, tmp_path)
    assert [w["text"] for w in result["words"]] == ["Hello", "Goodbye"]
    assert result["warnings"]


def test_isolated_voice_retimes_only_with_fresh_measurements(tmp_path, client, monkeypatch):
    wav = audio(tmp_path, 45)
    monkeypatch.setattr(speech, "speech_regions", lambda piece: [(19, 19.5)])
    responses = [[], [word("Hey", 0, 0.1), word("Sam", 6, 6.25)],
                 [word("Hey", 1.87, 2), word("Sam", 2, 2.4)]]
    monkeypatch.setattr(client, "_post_chunk", lambda *_: {"words": responses.pop(0)})
    result = client.transcribe(wav, tmp_path)
    assert [w["start"] for w in result["words"]] == pytest.approx([18.87, 19])
    assert result["speech_repairs"][0]["requests"] == 2
    assert not result["warnings"]


def test_empty_correctly_splits_neighbouring_regions_and_avoids_identical_retries():
    assert not voice_supported([word("Mystery", 1, 12)], [(5.95, 6.3)])
    assert uncovered_speech([], 0, 10, [(4.95, 5.2)]) == []
    assert uncovered_speech([], 0, 30, [(7, 7.5), (8, 8.5), (15.5, 16)]) == [
        (0, 1, 12),
        (0, 12, 22),
    ]
