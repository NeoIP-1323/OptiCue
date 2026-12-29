"""Final track checks and local Chinese conversion, with fake models and generated media."""

from unittest.mock import Mock

import pytest

from app.languages import chinese_conversion
from app.progress import plan_stages
from app.quality import finish_cues
from app.segmentation import Policy
from app.speech import HttpSpeechClient
from app.translate import _missing_reason, consistency_flags
from conftest import wait_done
from test_embedded_media import _mux


@pytest.mark.parametrize("label,target,before,after", [
    ("简体中文", "zh-Hant", "我们看见了这条鱼，Sam！", "我們看見了這條魚，Sam！"),
    ("繁體中文", "zh-Hans", "我們看見了這條魚，Sam！", "我们看见了这条鱼，Sam！"),
    ("Chinese", "zh-Hans", "我們見過嗎？", "我们见过吗？"),
])
def test_script_only_export_uses_opencc_and_keeps_timing(make_client, sample_video, tmp_path, monkeypatch,
                                                        label, target, before, after):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    chat = Mock(side_effect=AssertionError("Unexpected language model request"))
    monkeypatch.setattr(pipe.llm, "chat", chat)
    monkeypatch.setattr(pipe.speech, "transcribe", Mock(side_effect=AssertionError("Unexpected speech")))
    media = tmp_path / "track.mkv"
    time = "00:00:00,725 --> 00:00:02,820"
    _mux(sample_video, media, "srt", [("zho", label, f"1\n{time}\n{before}\n")])
    create = client.post("/api/v1/jobs", files={"file": (media.name, media.read_bytes())}, data={
        "subtitle_stream": 2, "target_language": target, "review_mode": "off", "research_enabled": "false",
    })
    assert create.status_code == 202, create.text
    jid = create.json()["job_id"]
    stages = ["reading-subtitles", "converting-script"]
    assert client.get("/api/v1/jobs/" + jid).json()["planned_stages"] == stages
    pipe.run_job(jid)
    job = wait_done(client, jid)
    assert job["status"] == "done", job.get("error")
    assert job["planned_stages"] == stages
    assert not job["translation_skip_reason"]
    assert job["translation_made"] and not job["research_ran"]
    assert "converting-script" in job["quality"]["stage_seconds"]
    chat.assert_not_called()
    pipe.speech.transcribe.assert_not_called()
    for key, text in (("original_srt", before), ("translated_srt", after)):
        body = client.get(job["downloads"][key]).text
        assert text in body and time in body


def test_chinese_audio_keeps_ai_review_optional(make_client, sample_video):
    client = make_client({"speech": {"language": "Chinese", "words": [
        {"text": "这条鱼很好。", "start": .5, "end": 2.75},
    ]}})
    create = client.post("/api/v1/jobs", files={"file": ("demo.mp4", sample_video.read_bytes())}, data={
        "target_language": "zh-Hant", "review_mode": "focused", "research_enabled": "false",
        "audio_preprocessing": "false",
    })
    job = wait_done(client, create.json()["job_id"])
    assert job["status"] == "done", job.get("error")
    assert job["planned_stages"] == ["extracting", "transcribing", "converting-script", "double-checking"]
    assert "這條魚很好。" in client.get(job["downloads"]["translated_srt"]).text
    assert "这条鱼很好。" in client.get(job["downloads"]["original_srt"]).text


def test_conversion_scope_and_plan():
    for code in ("zh-Hant", "zh-Hans"):
        assert not chinese_conversion(code, code)
        assert not chinese_conversion("none", code)
        assert not chinese_conversion(code, "yue")
        assert not chinese_conversion(code, "ja")
        assert not chinese_conversion(code, None)
        assert chinese_conversion(code, "Chinese")
    assert plan_stages(True, False, True, "full", convert_script=True, embedded=True) == [
        "reading-subtitles", "researching", "converting-script", "double-checking"
    ]


@pytest.mark.parametrize("declaration", ["health", "response", "final"])
def test_unusable_hint_reserves_progress_for_translation(make_client, sample_video, monkeypatch, declaration):
    client = make_client(START_WORKER="false")
    pipe = client.app.state.pipeline
    reply = {"language": None, "language_source": "unknown", "text": "Hello",
             "words": [{"text": "Hello", "start": 0, "end": 1}]}
    if declaration == "final":
        def recognize(wav, work, progress, **kwargs):
            progress(1.0)
            return {**reply, "hint_ignored": True}
        monkeypatch.setattr(pipe.speech, "transcribe", recognize)
    else:
        speech = HttpSpeechClient("http://speech.invalid")
        monkeypatch.setattr(speech, "health", lambda: {"speech_hints": ["en"]} if declaration == "health" else {})
        monkeypatch.setattr(speech, "_post_chunk", Mock(return_value=reply))
        monkeypatch.setattr(speech, "release", lambda: True)
        monkeypatch.setattr(pipe, "speech", speech)
    response = client.post("/api/v1/jobs", files={"file": ("test.mp4", sample_video.read_bytes())}, data={
        "spoken_language": "yue", "target_language": "yue", "research_enabled": "false",
        "review_mode": "off", "audio_preprocessing": "false",
    })
    jid = response.json()["job_id"]
    writes = []
    update = pipe.db.update_job

    def record(job_id, **fields):
        if "percent" in fields:
            writes.append((fields["stage"], fields["percent"]))
        update(job_id, **fields)

    monkeypatch.setattr(pipe.db, "update_job", record)
    pipe.run_job(jid)
    job = wait_done(client, jid)
    assert job["status"] == "done", job.get("error")
    assert job["speech_info"]["hint_ignored"] and job["translation_made"]
    assert job["planned_stages"] == ["extracting", "transcribing", "translating"]
    assert max(value for stage, value in writes if stage == "transcribing") < 50
    assert next(value for stage, value in writes if stage == "translating") < 50
    values = [value for _, value in writes]
    assert values == sorted(values) and values[-1] == 100


@pytest.mark.parametrize("script,text,convert", [
    ("zh-Hant", "這條魚", False), ("zh-Hant", "这条鱼", True),
    ("zh-Hans", "这条鱼", False), ("zh-Hans", "這條魚", True),
])
def test_generic_chinese_hint_respects_actual_transcript(make_client, sample_video, script, text, convert):
    client = make_client({"speech": {"language": "Chinese", "words": [
        {"text": text, "start": 0, "end": 1.5},
    ]}, "llm_fail": "No model needed"})
    response = client.post("/api/v1/jobs", files={"file": ("test.mp4", sample_video.read_bytes())}, data={
        "spoken_language": script, "target_language": script, "research_enabled": "false",
        "review_mode": "off", "audio_preprocessing": "false",
    })
    job = wait_done(client, response.json()["job_id"])
    assert job["status"] == "done", job.get("error")
    assert job["translation_made"] is convert
    assert ("converting-script" in job["planned_stages"]) is convert
    assert "translating" not in job["planned_stages"]
    assert text in client.get(job["downloads"]["original_srt"]).text
    if convert:
        wanted = "這條魚" if script == "zh-Hant" else "这条鱼"
        assert wanted in client.get(job["downloads"]["translated_srt"]).text


def test_glossary_flags_are_rechecked_on_final_lines_independently():
    doc = {"status": "saved", "translations": {"terms": [{"source": "ルナ", "translated": "Luna"}]}}
    source = [{"id": 1, "text": "ルナが来た"}, {"id": 2, "text": "ルナは元気だ"}]
    flags = consistency_flags(source, {1: "露娜來了", 2: "Luna很好"}, doc)
    assert len(flags) == 1
    flags.append({**flags[0], "reason": _missing_reason("Luna")})
    flags.append({"cue_id": 1, "kind": "translation_flag", "reason": "translator unsure"})
    for text, resolved in [("是Luna來了", True), ("是Lunatic來了", False)]:
        cues = [{"id": 1, "start": .1, "end": 2.4, "original_text": "ルナが来た", "text": text}]
        report = finish_cues(cues, [], translated=True, clean_marks=False, duration=4, policy=Policy(),
                             target="zh-Hant", flags=flags, document=doc, embedded=True)[-1]
        assert len(report["resolved"]) == (2 if resolved else 0)
        assert report["corrected_ids"] == ([1] if resolved else [])
        assert len(report["issues"]) == (1 if resolved else 3)
        assert report["issues"][-1]["reason"] == "translator unsure"
        assert report["after"] == len(report["issues"])
    assert len(flags) == 3
