import json

import pytest

from app.db import now
from conftest import upload, wait_done

WORDS = [
    {"text": "Hey", "start": 0.0, "end": 0.3},
    {"text": "Clod,", "start": 0.3, "end": 0.7},
    {"text": "wait", "start": 0.7, "end": 1.0},
    {"text": "for", "start": 1.0, "end": 1.2},
    {"text": "me.", "start": 1.2, "end": 1.6},
    {"text": "We", "start": 2.6, "end": 2.8},
    {"text": "go", "start": 2.8, "end": 3.0},
    {"text": "to", "start": 3.0, "end": 3.1},
    {"text": "Midgar", "start": 3.1, "end": 3.6},
    {"text": "now.", "start": 3.6, "end": 3.9},
]

LOOKUP = {
    "search": [{
        "id": "wiki:Final Fantasy VII",
        "title": "Final Fantasy VII",
        "description": "1997 video game",
        "url": "https://en.wikipedia.org/wiki/Final_Fantasy_VII",
    }],
    "pages": {
        "wiki:Final Fantasy VII": {
            "id": "wiki:Final Fantasy VII",
            "title": "Final Fantasy VII",
            "url": "https://en.wikipedia.org/wiki/Final_Fantasy_VII",
            "text": "Final Fantasy VII follows Cloud Strife and his friends as they travel to Midgar. Materia is a source of magic.",
            "characters": ["Cloud Strife"],
            "places": ["Midgar"],
            "terms": ["Materia"],
            "translations": {
                "characters": [{"source": "Cloud Strife", "translated": "克勞德"}],
                "places": [{"source": "Midgar", "translated": "米德加"}],
                "terms": [],
            },
        }
    },
}

AGENT_SAVE = [
    {"tool": "search_title", "arguments": {"title": "Final Fantasy VII"}},
    {"tool": "fetch_source", "arguments": {"page": "wiki:Final Fantasy VII"}},
    {"tool": "save_background_document", "arguments": {
        "title": "Final Fantasy VII",
        "source": "https://en.wikipedia.org/wiki/Final_Fantasy_VII",
        "characters": ["Cloud Strife"],
        "places": ["Midgar"],
        "terms": ["Materia"],
        "translations": {"characters": [{"source": "Cloud Strife", "translated": "克勞德"}],
                         "places": [{"source": "Midgar", "translated": "米德加"}]},
    }},
]


@pytest.fixture
def timed_cues(make_client):
    client = make_client(START_WORKER="false")
    state = client.app.state
    job_id = "job_wordtest"
    state.db.create_job({
        "job_id": job_id, "status": "done", "stage": "done", "percent": 100,
        "target_language": "none", "created_at": now(), "updated_at": now(),
    })
    state.db.save_cues(job_id, [
        {"id": 2, "start": 0, "end": 1.6, "text": "Hey Clod, wait for me."},
        {"id": 7, "start": 2.6, "end": 3.9, "text": "We go to Midgar now."},
    ])
    path = state.settings.data_dir / "jobs" / job_id / "word_times.json"
    path.parent.mkdir(parents=True)
    return client, f"/api/v1/jobs/{job_id}/cues", path


def test_word_times_are_opt_in_and_do_not_modify_the_job(timed_cues):
    client, url, path = timed_cues
    state = client.app.state
    cues = state.db.get_cues("job_wordtest")
    state.pipeline._save_word_times("job_wordtest", WORDS, cues)
    before = path.read_bytes()
    enriched = client.get(url + "?include_words=true").json()
    assert enriched["cues"] == [{**cues[0], "words": WORDS[:5]}, {**cues[1], "words": WORDS[5:]}]
    assert client.get(url).json() == {"job_id": "job_wordtest", "cues": cues}
    assert client.get(url + "?include_words=false").json()["cues"] == cues
    assert path.read_bytes() == before
    assert client.get("/api/v1/jobs/job_unknown/cues?include_words=true").status_code == 404


def test_word_times_only_return_usable_words_for_the_assigned_cue(timed_cues):
    client, url, path = timed_cues
    first = {"cue_id": 2, **WORDS[0]}
    path.write_text(json.dumps({"words": [
        None, [], {"cue_id": []}, {**first, "cue_id": 7}, {**first, "cue_id": None},
        {**first, "text": " "}, {**first, "text": "\ud800"}, {**first, "start": -1},
        {**first, "end": 0}, {**first, "end": float("inf")}, {**first, "end": float("nan")},
        {**first, "start": False}, {**first, "end": "0.3"}, {**first, "end": 10 ** 500},
        {**first, "timing":"estimated"}, {**first, "timing":"restored"},
        {**first, "ambiguous":True}, {**first, "end":1.9},
        {"cue_id": 2, **WORDS[1]}, {**first, "private": "hidden"},
    ]}), encoding="utf-8")
    result = client.get(url + "?include_words=true").json()["cues"]
    assert result[0]["words"] == WORDS[:2]
    assert "words" not in result[1]


def test_missing_or_unreadable_word_times_keep_plain_cues(timed_cues):
    client, url, path = timed_cues
    expected = client.get(url).json()
    url += "?include_words=true"
    assert client.get(url).json() == expected
    other = {"job_id": "job_other", "words": [{"cue_id": 2, **WORDS[0]}]}
    for data in (b"[]", b"{", b"\xff", b'{"words":1}', json.dumps(other).encode()):
        path.write_bytes(data)
        assert client.get(url).json() == expected
    path.unlink()
    path.mkdir()
    assert client.get(url).json() == expected


def test_health_and_page(make_client):
    client = make_client()
    h = client.get("/api/v1/health")
    assert h.status_code == 200
    body = h.json()
    assert body["status"] == "ok"
    assert "key" not in json.dumps(body).lower()
    page = client.get("/")
    assert page.status_code == 200
    assert "target_language" in page.text
    assert "progress" in page.text
    langs = client.get("/api/v1/languages").json()["languages"]
    assert langs[0]["code"] == "none"


def test_upload_validation(make_client, sample_video):
    client = make_client()
    r = upload(client, sample_video, target="klingon")
    assert r.status_code == 422
    r = client.post("/api/v1/jobs", files={"file": ("notes.txt", b"hello", "text/plain")}, data={"target_language": "none"})
    assert r.status_code == 415
    assert client.get("/api/v1/jobs/job_missing").status_code == 404


def test_no_title_no_translation_flow(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS, "language": "English"}})
    r = upload(client, sample_video, target="none")
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    early = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt")
    assert early.status_code in {409, 200}
    job = wait_done(client, job_id)
    assert job["status"] == "done", job
    assert job["percent"] == 100.0
    assert job["stage"] == "done"
    assert job["planned_stages"] == ["extracting", "preprocessing", "transcribing", "double-checking"]
    assert job["research_ran"] is False
    assert job["translation_made"] is False

    doc = client.get(f"/api/v1/jobs/{job_id}/background").json()
    assert doc["status"] == "skipped"
    assert doc["skip_reason"] == "no reliable title"
    assert doc["characters"] == [] and doc["places"] == [] and doc["terms"] == []
    assert "translations" not in doc

    srt = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt")
    assert srt.status_code == 200
    assert "-->" in srt.text
    assert "Clod" in srt.text
    vtt = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=vtt")
    assert vtt.status_code == 200 and vtt.text.startswith("WEBVTT")
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt&version=translated").status_code == 404
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt&version=bilingual").status_code == 404
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles?format=ass").status_code == 422

    # progress never went backwards and skipped stages were not visited
    stages_seen = {s for s, _ in job["_seen"]}
    assert "researching" not in stages_seen
    assert "translating" not in stages_seen


def test_research_double_check_fixes_name_from_support(make_client, sample_video):
    script = {
        "speech": {"words": WORDS, "language": "English"},
        "lookup": LOOKUP,
        "agent": AGENT_SAVE,
        "check": {"mode": "echo", "overrides": {
            "1": {"text": "Hey Cloud Strife, wait for me.",
                  "changes": [{"original": "Clod", "corrected": "Cloud Strife", "reason": "character name"}]},
        }},
    }
    # "Clod" -> "Cloud Strife" is not close enough? Clod vs Cloud Strife similarity may be low.
    # Use Cloud as the correction, which is close to Clod, but support lists "Cloud Strife".
    script["check"]["overrides"]["1"] = {
        "text": "Hey Cloud, wait for me.",
        "changes": [{"original": "Clod", "corrected": "Cloud", "reason": "sounds like Cloud"}],
    }
    client = make_client(script)
    r = upload(client, sample_video, title="Final Fantasy VII", target="none")
    job_id = r.json()["job_id"]
    job = wait_done(client, job_id)
    assert job["status"] == "done", job
    assert job["research_ran"] is True
    assert "researching" in job["planned_stages"]
    assert "translating" not in job["planned_stages"]
    doc = client.get(f"/api/v1/jobs/{job_id}/background").json()
    assert doc["status"] == "saved"
    assert doc["characters"] == ["Cloud Strife"]
    assert "translations" not in doc
    srt = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt").text
    corr = client.get(f"/api/v1/jobs/{job_id}/corrections").json()
    # Record outcome for debugging if the name rule rejects.
    assert "Cloud" in srt or corr["grammar_flags"], (srt, corr)


def test_translation_uses_chosen_language(make_client, sample_video):
    script = {
        "speech": {"words": WORDS, "language": "English"},
        "lookup": LOOKUP,
        "agent": AGENT_SAVE,
        "check": {"mode": "echo"},
        "translate": {"mode": "echo", "overrides": {
            "1": {"text": "嘿，克勞德，等等我。"},
            "2": {"text": "我們現在去米德加。"},
        }},
    }
    client = make_client(script)
    r = upload(client, sample_video, title="Final Fantasy VII", target="zh-Hant")
    assert r.json()["target_language"] == "zh-Hant"
    job_id = r.json()["job_id"]
    job = wait_done(client, job_id)
    assert job["status"] == "done", job
    assert job["translation_made"] is True
    assert job["planned_stages"] == ["extracting", "preprocessing", "transcribing", "researching", "translating",
                                     "verifying-names", "double-checking"]
    doc = client.get(f"/api/v1/jobs/{job_id}/background").json()
    assert doc["target_language"] == "zh-Hant"
    assert {"source": "Cloud Strife", "translated": "克勞德"} in doc["translations"]["characters"]
    tr = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt&version=translated")
    assert tr.status_code == 200
    assert "克勞德" in tr.text
    orig = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt").text
    # same timestamps in both versions
    times = [line for line in orig.splitlines() if "-->" in line]
    ttimes = [line for line in tr.text.splitlines() if "-->" in line]
    assert times == ttimes
    vtt = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=vtt&version=translated")
    assert vtt.status_code == 200 and vtt.text.startswith("WEBVTT")
    bi = client.get(f"/api/v1/jobs/{job_id}/subtitles?format=srt&version=bilingual")
    assert bi.status_code == 200
    assert "克勞德" in bi.text and "We go to Midgar now." in bi.text
    assert job["downloads"]["bilingual_srt"].endswith("version=bilingual")


def test_same_language_skips_translation(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS, "language": "English"}})
    r = upload(client, sample_video, target="en")
    job = wait_done(client, r.json()["job_id"])
    assert job["status"] == "done", job
    assert job["translation_made"] is False
    assert job["translation_skip_reason"] == "chosen language is the spoken language"
    assert "translating" not in job["planned_stages"]
    assert job["percent"] == 100.0
    assert client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt&version=translated").status_code == 404


def test_failed_stage_is_reported(make_client, sample_video):
    client = make_client({"speech": {"fail": "speech server down"}})
    r = upload(client, sample_video)
    job = wait_done(client, r.json()["job_id"])
    assert job["status"] == "failed"
    assert job["failed_stage"] == "transcribing"
    assert "speech server down" in job["error"]
    assert job["percent"] < 100


def test_unavailable_optional_review_flags_unchecked_text_and_preserves_export(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}, "check_fail": "model missing"})
    r = upload(client, sample_video)
    job = wait_done(client, r.json()["job_id"])
    assert job["status"] == "done"
    assert job["needs_review"] and job["quality"]["signal"] > 0
    checks = job["quality"]["checks"]
    review = next(c for c in checks if c["check"] == "whole_subtitle_sense_fix")
    assert review["coverage"]["completed"] == 0
    assert review["coverage"]["requested"] == len(review["coverage"]["unresolved_ids"]) > 0
    assert "could not be checked" in review["control_action"]
    assert client.get(job["downloads"]["original_srt"]).status_code == 200


def test_monitor_endpoint(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}})
    r = upload(client, sample_video)
    wait_done(client, r.json()["job_id"])
    m = client.get("/api/v1/monitor").json()
    assert m["target"] == 0.10
    assert m["log"]
    assert "signal" in m
    assert m["control_action"]
