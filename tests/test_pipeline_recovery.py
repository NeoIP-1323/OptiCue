"""Simulate interruptions without a model, network or personal media."""

import json
from unittest.mock import Mock

import pytest

from app.checkpoints import Recovery, ResumableModel
from app.config import Settings
from app.file_validation import verified_exports
from app.quality import finish_cues, source_span
from app.segmentation import Policy
from conftest import upload
from test_api import WORDS


def test_checkpoint_requires_media_settings_model_and_payload(tmp_path):
    media = tmp_path / "錄音 file"
    media.write_bytes(b"recording")
    settings = Settings(data_dir=tmp_path)
    job = dict(media_path=str(media), job_id="job_resume", review_mode="full")
    recovery = Recovery(job, settings)
    names = {"texts": {2: "two", 11: "eleven"}}
    recovery.save("names", names, ["abc"])
    assert recovery.load("names", ["abc"])["texts"]["11"] == "eleven"
    assert not recovery.load("names", ["abcd"])
    assert not Recovery(dict(job, review_mode="off"), settings).load("names", ["abc"])
    assert Recovery(dict(job, audio_preprocessing=1), settings).load("names", ["abc"])
    assert not Recovery(dict(job, audio_preprocessing=0), settings).load("names", ["abc"])
    settings.llm_model = "different"
    assert not Recovery(job, settings).load("names", ["abc"])
    settings.llm_model = ""
    media.write_bytes(b"changed recording")
    assert not Recovery(job, settings).load("names", ["abc"])
    record = recovery.root / "names.json"
    record.write_text(record.read_text().replace("eleven", "modified"), encoding="utf8")
    assert not recovery.load("names", ["abc"])
    record.write_text("{", encoding="utf8")
    assert not recovery.load("names", ["abc"])


def test_model_checkpoint_only_reuses_same_structured_prompt_after_restart(tmp_path):
    job = dict(media_path=str(tmp_path), job_id="job_resume")
    recovery = Recovery(job, Settings(data_dir=tmp_path))
    client = Mock()
    client.chat.return_value = {"content": '{"cues":[{"id":1,"text":"hello"}]}'}
    prompt = [{"role": "user", "content": "original prompt"}]
    model = ResumableModel(client, recovery)
    model.chat(prompt, json_mode=True)
    assert client.chat.call_count == 1
    resumed = ResumableModel(client, recovery)
    resumed.chat(prompt, json_mode=True)
    assert client.chat.call_count == 1
    resumed.chat(prompt, json_mode=True)  # an explicit retry in this attempt
    resumed.chat(prompt, json_mode=True, tools=[{"name": "search"}])
    resumed.chat([{"role": "user", "content": "changed"}], json_mode=True)
    assert client.chat.call_count == 4
    recovery.complete()
    assert not recovery.root.exists()


@pytest.mark.parametrize("step", ["_translate", "_review", "_finalize", "_finish"])
def test_requeue_after_interruption_preserves_only_one_result(make_client, sample_video, monkeypatch, step):
    client = make_client({"speech": {"words": WORDS, "language": "English"}}, START_WORKER="false")
    pipe = client.app.state.pipeline
    db = pipe.db
    jid = upload(client, sample_video, target="zh-Hant").json()["job_id"]

    class Interrupted(BaseException):
        pass

    with monkeypatch.context() as m:
        m.setattr(pipe, step, Mock(side_effect=Interrupted))
        with pytest.raises(Interrupted):
            pipe.run_job(jid)
    assert jid in db.unfinished_running()
    db.add_monitor(jid, {"check": "interrupted_attempt"})
    db.add_correction(jid, dict(cue_id=1, kind="grammar_flag", reason="interrupted_attempt"))
    pipe.run_job(jid)
    job = db.get_job(jid)
    assert job["status"] == "done", job["error"]
    report = json.loads(job["quality"])
    assert report["checkpoints_reused"] >= (1 if step == "_translate" else 2)
    assert not any(r["reason"] == "interrupted_attempt" for r in db.get_corrections(jid))
    folder = pipe.settings.data_dir / "jobs" / jid
    assert not (folder / "recovery").exists()
    words = json.loads((folder / "word_times.json").read_text(encoding="utf8"))
    assert len(words["words"]) == len(WORDS)
    assert len(words["spans"]) == len(db.get_cues(jid))
    assert all(w["cue_id"] for w in words["words"])
    assert (folder / "translated.vtt").is_file()


def test_rounded_validation_clamps_media_preserves_source_correction_and_reports_short_cues():
    cue = dict(
        id=1,
        start=1.25,
        end=2,
        word_start=0,
        word_end=1,
        original_text="Won",
        corrected_text="One",
        text="short\ntranslation",
    )
    words = [dict(start=1.25, end=1.4, text="Won", timing="estimated")]
    checks = finish_cues(
        [cue], words, translated=True, clean_marks=False, duration=1.4006, policy=Policy(), target="fr"
    )
    assert cue["end"] == 1.400
    assert cue["corrected_text"] == "One" and cue["translated_text"] == "short translation"
    assert source_span(cue)["source_changes"]
    assert checks[-1]["signal"]["estimated"] == 1
    reasons = {r["reason"] for r in checks[-1]["issues"]}
    assert {"Brief subtitle", "Reading speed above limit"} <= reasons
    assert len(verified_exports([cue], True, 1.4006)) == 4
    with pytest.raises(ValueError, match="Invalid exported timing"):
        verified_exports([cue], True, 1.399)
    cue["end"] = cue["start"]
    with pytest.raises(ValueError):
        verified_exports([cue], True, 1.4)


def test_name_check_uses_validated_work_even_when_the_name_search_returns_nothing():
    from app.name_lookup import _PageCache

    source = "https://example.org/valid"
    lookup = Mock()
    lookup.collect_research_pages.return_value = [dict(text="First character", url=source)]
    lookup.search.return_value = []
    cache = _PageCache(lookup, "Story", "en", "fr", {})
    cache.use_verified_work(
        dict(source=source, status="saved", source_identity={"url": source, "entity_id": "Q123"})
    )
    for query in ("Story", "Story First", "Story Second"):
        pages, _ = cache.get(query)
        assert pages[0]["url"] == source
    lookup.collect_research_pages.assert_called_once()
    assert lookup.search.call_count == 2
