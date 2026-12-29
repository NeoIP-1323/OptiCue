"""Real local media round trips and metadata edge cases, without speech or an LLM."""

import json
import subprocess

import pytest

from app import embedded
from app.embedded import EmbeddedError, extract_subtitles, probe_subtitles


def _mux(sample, output, codec, tracks):
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(sample)]
    for i, (tag, title, content) in enumerate(tracks):
        path = output.parent / f"subs_{i}.srt"
        path.write_text(content, encoding="utf-8")
        cmd.extend(["-i", str(path)])
    cmd.extend(["-map", "0", "-c:v", "copy", "-c:s", codec])
    # Decoding AAC avoids shifting all MKV streams by a frame of AAC priming.
    cmd.extend(["-c:a", "pcm_s16le" if output.suffix == ".mkv" else "copy"])
    for i, (tag, title, _) in enumerate(tracks):
        cmd.extend([
            "-map", f"{i+1}:s", f"-metadata:s:s:{i}", f"language={tag}", f"-metadata:s:s:{i}",
            f"title={title}", f"-disposition:s:{i}", "forced" if i else "default+hearing_impaired",
        ])
    subprocess.run(cmd + [str(output)], check=True, timeout=15,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


EN = "1\n00:00:00,630 --> 00:00:01,720\n<i>Hi there!</i>\n\n2\n00:00:02,520 --> 00:00:03,550\nGood bye!\n"
IT = "1\n00:00:00,970 --> 00:00:02,530\nCiao a tutti!\nÈ un bel giorno.\n"


def test_two_tracks_absolute_index_metadata_and_no_audio(sample_video, tmp_path, monkeypatch):
    media = tmp_path / "字幕 film.mkv"
    _mux(sample_video, media, "srt", [("eng", "English SDH", EN), ("ita", "Italiano", IT)])
    _mux(sample_video, tmp_path / "new.mkv", "srt", [("ita", "Italiano", IT)])
    calls = []
    popen = subprocess.Popen

    def launch(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
        return popen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = probe_subtitles(media)
    assert (result["width"], result["height"]) == (160, 120)
    assert result["duration"] == pytest.approx(4, abs=0.03)
    assert result["tracks"] == [
        dict(index=2, codec="subrip", title="English SDH", language="en", language_name="English",
             default=True, forced=False, hearing_impaired=True, supported=True),
        dict(index=3, codec="subrip", title="Italiano", language="it", language_name="Italian",
             default=False, forced=True, hearing_impaired=False, supported=True),
    ]
    assert extract_subtitles(media, 3) == [
        {"start": 0.97, "end": 2.53, "text": "Ciao a tutti! È un bel giorno."}
    ]
    assert len(calls) == 2
    assert calls[1][calls[1].index("-map") + 1] == "0:3"
    assert "-an" in calls[1] and "-vn" in calls[1]
    assert probe_subtitles(media)["fingerprint"] == result["fingerprint"]
    assert embedded.selected_track(result, 3, result["fingerprint"])["language"] == "it"
    (tmp_path / "new.mkv").replace(media)
    changed = probe_subtitles(media)
    assert changed["fingerprint"] != result["fingerprint"]
    with pytest.raises(EmbeddedError, match="changed"):
        embedded.selected_track(changed, 2, result["fingerprint"])


@pytest.mark.parametrize(("ext", "codec"), [("mp4", "mov_text"), ("mkv", "ass"), ("mkv", "webvtt")])
def test_preserves_delayed_start_and_gaps(sample_video, tmp_path, ext, codec):
    media = tmp_path / f"clip.{ext}"
    _mux(sample_video, media, codec, [("eng", "Main", EN)])
    track, = probe_subtitles(media)["tracks"]
    assert track["supported"] and track["language"] == "en"
    assert extract_subtitles(media, track["index"]) == [
        {"start": 0.63, "end": 1.72, "text": "Hi there!"},
        {"start": 2.52, "end": 3.55, "text": "Good bye!"},
    ]


def test_missing_tracks_and_bad_index(sample_video):
    assert probe_subtitles(sample_video)["tracks"] == []
    for index in (0, 1, 100, -1, "0:s"):
        with pytest.raises(EmbeddedError):
            extract_subtitles(sample_video, index)


def test_bitmap_tracks_remain_visible_without_becoming_text_inputs(tmp_path, monkeypatch):
    data = json.dumps({"streams": [
        {"codec_type": "subtitle", "index": 8, "codec_name": "hdmv_pgs_subtitle",
         "tags": {"language": "jpn", "title": "日本語"}},
        {"codec_type": "subtitle", "index": 10, "codec_name": "dvd_subtitle"},
        {"codec_type": "subtitle", "index": 12, "codec_name": "unknown"},
    ]})
    monkeypatch.setattr(embedded, "_read", lambda *args: data)
    media = tmp_path / "file.mkv"
    media.touch()
    result = probe_subtitles(media)
    assert result["duration"] is None and result["height"] is None
    tracks = result["tracks"]
    assert tracks[0]["language_name"] == "Japanese"
    assert all(not t["supported"] for t in tracks)
    assert tracks[1]["language"] is None
    with pytest.raises(EmbeddedError, match="supported text"):
        embedded.selected_track(result, 8)
    with pytest.raises(EmbeddedError, match="no longer available"):
        embedded.selected_track(result, 5)


@pytest.mark.parametrize(("tag", "title", "expected"), [
    ("und", "Italian SDH", "it"), ("ita", "", "it"), ("deu", "", "de"), ("fre", "", "fr"),
    ("pt_BR", "", "pt"), ("zh-Hant-TW", "", "zh-Hant"), ("chi", "中文繁體", "zh-Hant"),
    ("zho", "简体中文", "zh-Hans"), ("cmn", "", "zh"), ("yue", "", "yue"),
    ("und", "English / Italian", None), ("und", "Full subtitles", None),
    ("und", "Italiano (SDH)", "it"), ("und", "CHT", "zh-Hant"), ("und", "English / 中文", None),
])
def test_language_metadata(tag, title, expected):
    assert embedded._language(tag, title) == expected


def test_overlaps_format_tags_and_literal_dialogue():
    body = (
        "1\r\n00:00:00,500 --> 00:00:03,000\r\n{\\an8}<i>1 < 2 &amp; 3 > 2</i>\r\n\r\n"
        "2\r\n00:00:01,000 --> 00:00:02,000\r\n<font color='red'>[door]</font>\r\n\r\n"
        "3\r\n00:00:03,000 --> 00:00:03,500\r\n{curly} &lt;3\r\n\r\n"
    )
    assert embedded._parse_srt(body) == [
        {"start": 0.5, "end": 1.0, "text": "1 < 2 & 3 > 2"},
        {"start": 1.0, "end": 2.0, "text": "1 < 2 & 3 > 2 [door]"},
        {"start": 2.0, "end": 3.0, "text": "1 < 2 & 3 > 2"},
        {"start": 3.0, "end": 3.5, "text": "{curly} <3"},
    ]


def test_corrupt_or_excessive_input_fails_cleanly(tmp_path, monkeypatch):
    media = tmp_path / "bad.mp4"
    media.write_bytes(b"not a movie")
    with pytest.raises(EmbeddedError):
        probe_subtitles(media)
    with pytest.raises(EmbeddedError):
        embedded._parse_srt("1\n00:00:02,000 --> 00:00:02,000\nBad\n")
    monkeypatch.setattr(embedded, "_MAX_CUES", 1)
    with pytest.raises(EmbeddedError):
        embedded._parse_srt(EN)


def test_ass_drawing_commands_are_not_translated_as_dialogue():
    body = (
        '1\n00:00:00,250 --> 00:00:03,000\n<font size="18">m 0 0 l 0 12 -8 0 0 0</font>\n\n'
        '2\n00:00:00,950 --> 00:00:01,420\nm is the slope.\n\n'
    )
    assert embedded._parse_srt(body) == [{"start": 0.95, "end": 1.42, "text": "m is the slope."}]
