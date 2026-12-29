"""Protect speech boundaries and the link between subtitle warnings and edited lines."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.cues import build_cues
from app.db import Database
from app.file_validation import verified_exports
from app.pipeline import Pipeline
from app.quality import finish_cues
from app.reflow import reflow_translations
from app.segmentation import Policy, width
from app.subtitle_monitor import assign_cue_ids
from app.translate import _missing_reason


def passage():
    words = [
        dict(text="いろいろな花の種や、", start=1.0, end=2.2),
        dict(text="その畑に必要な道具を用意していた。", start=2.28, end=5.0),
        dict(text="ありがとう。", start=5.7, end=6.9),
    ]
    cues = build_cues(words)
    assert len(cues) == 3
    for cue, target in zip(cues, ("準備了各種花種", "還有耕種用的工具", "謝謝")):
        cue.update(original_text=cue["text"], corrected_text=cue["text"], text=target, translated_text=target)
    return cues, words


def test_dependent_list_rejoins_after_translation_at_real_word_edges():
    cues, words = passage()
    logs = [{"check": "name_coverage", "unresolved_ids": [1, 2, 3],
             "issues": [{"cue_id": 1, "reason": "One"}, {"cue_id": 2, "reason": "Two"}]}]
    words[1]["timing"] = "restored"
    old = deepcopy(words)
    cues[1]["corrected_text"] = cues[1]["corrected_text"].replace("畑", "庭")
    assert reflow_translations(cues, words, Policy(), logs, clean_marks=True) == {1: 1, 2: 1, 3: 2}
    assert words == old
    assert len(cues) == 2 and [c["id"] for c in cues] == [1, 2]
    first = cues[0]
    assert first["start"] == 1 and first["end"] == 5
    assert first["text"] == first["translated_text"] == "準備了各種花種還有耕種用的工具"
    assert "畑" in first["original_text"] and "庭" in first["corrected_text"]
    assert width(first["text"]) <= 42 < width(first["corrected_text"]) <= 84
    assert "\n" not in first["corrected_text"]
    assert [w["cue_id"] for w in assign_cue_ids(words, cues)] == [1, 1, 2]
    assert logs[0]["unresolved_ids"] == [1, 2]
    assert [i["cue_id"] for i in logs[0]["issues"]] == [1, 1]
    assert logs[1]["joins"] == [{"cue_id": 1, "input_ids": [1, 2]}]
    assert len(verified_exports(cues, True, 8)) == 4


@pytest.mark.parametrize("boundary", ["pause", "estimated", "segment", "speaker", "chunk", "missing",
                                      "separate", "corrected", "dialogue", "source", "target", "speed", "duration"])
def test_do_not_merge_weak_evidence_or_excess_text(boundary):
    cues, words = passage()
    policy = Policy()
    if boundary == "pause":
        words[0]["end"] -= 0.6  # Short display extension hides the real pause.
    elif boundary == "estimated":
        words[1]["timing"] = "estimated"
    elif boundary in {"segment", "speaker", "chunk"}:
        words[1][boundary] = 1
    elif boundary == "missing":
        words = []
    elif boundary == "separate":
        cues[0]["original_text"] += "。"
    elif boundary == "corrected":
        cues[0]["corrected_text"] = "花の種も用意しました。"
    elif boundary == "dialogue":
        cues[1]["text"] = "— 還有耕種用的工具"
    elif boundary == "source":
        cues[0]["corrected_text"] *= 4
    elif boundary == "target":
        cues[1]["text"] *= 3
    elif boundary == "speed":
        policy = Policy(cps=5)
    elif boundary == "duration":
        policy = Policy(seconds=3)
    old = deepcopy(cues)
    logs = []
    assert not reflow_translations(cues, words, policy, logs)
    assert cues == old and not logs


def test_not_limited_to_one_language_pair():
    cues, words = passage()
    for cue, src, dst in zip(cues, ("The first half of the story and", "the ending are missing."),
                             ("Il manque le début", "et la fin.")):
        cue.update(original_text=src, corrected_text=src, text=dst)
    reflow_translations(cues, words, Policy(), [])
    assert cues[0]["text"] == "Il manque le début et la fin."
    assert cues[0]["corrected_text"] == "The first half of the story and the ending are missing."


def test_neighbouring_spelling_cannot_clear_wrong_translation():
    cues, words = passage()
    cues[0].update(text="花種")
    cues[1].update(text="還有種子和農具")
    reflow_translations(cues, words, Policy(), [])
    assert len(cues) == 2
    entry = dict(source="花の種", translated="種子")
    flag = dict(cue_id=1, kind="translation_flag", reason=_missing_reason("種子"), support_entry="花の種")
    summary = finish_cues(cues, words, translated=True, clean_marks=True, duration=7, policy=Policy(),
                          target="zh-Hant", flags=[flag], document=dict(status="saved", translations={"terms": [entry]}))
    assert not summary[-1]["resolved"]
    assert any(issue["reason"] == flag["reason"] for issue in summary[-1]["issues"])


@pytest.mark.parametrize("media", ["landscape", "portrait", "embedded"])
def test_final_files_and_diagnostics_agree_with_editor_after_review(tmp_path, media):
    cues, words = passage()
    db = Database(tmp_path / "local.sqlite")
    pipe = Pipeline(Settings(data_dir=tmp_path), db, None, None, None)
    pipe._set_stage = Mock()
    pipe._speech_info = dict(duration=8, width=720 if media == "portrait" else 1920, height=1080)
    if media == "embedded":
        pipe._subtitle_track = {"index": 3}
        words = []
    job = {"job_id": "job_x", "target_language": "zh-Hant"}
    try:
        for jid in ("job_x", "job_other"):
            db.add_correction(jid, dict(cue_id=2, kind="translation_flag", reason="Check the tool name"))
            db.add_correction(jid, dict(cue_id=3, kind="grammar_flag", reason="Check thanks"))
            db.add_monitor(jid, dict(check="name_lookup", failed_batch_ids=[[1, 2], [3]],
                                     unresolved=[dict(cue_id=2, reason="No matching page")]))
        logs = [dict(check="translation_coverage", signal=dict(completed=2, unresolved_ids=[3]))]
        pipe._finalize(job, cues, "Japanese", True, words, logs)
        applied = media == "landscape"
        count = 2 if applied else 3
        assert len(db.get_cues("job_x")) == count
        assert logs[0]["signal"] == dict(completed=2, unresolved_ids=[count])
        assert [r["cue_id"] for r in db.get_corrections("job_x")] == [count - 1, count]
        assert [r["cue_id"] for r in db.get_corrections("job_other")] == [2, 3]
        findings = {r["job_id"]: r for r in db.get_monitor() if r["check"] == "name_lookup"}
        assert findings["job_x"]["unresolved"][0]["cue_id"] == count - 1
        assert findings["job_x"]["failed_batch_ids"] == ([[1], [2]] if applied else [[1, 2], [3]])
        assert findings["job_other"]["failed_batch_ids"] == [[1, 2], [3]]
        issues = {(i["cue_id"], i["reason"]) for i in logs[-1]["issues"]}
        assert {(count - 1, "Check the tool name"), (count, "Check thanks")} <= issues
        path = tmp_path / "jobs/job_x/word_times.json"
        if applied:
            timing = json.loads(path.read_text(encoding="utf-8"))
            assert [w["cue_id"] for w in timing["words"]] == [1, 1, 2]
            assert timing["spans"][0]["word_end"] == 2
            assert (1, "May wrap on screen") in issues
        elif media == "embedded":
            assert not path.exists()
    finally:
        db.close()
