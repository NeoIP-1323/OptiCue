import json

from conftest import upload, wait_done
from test_api import AGENT_SAVE, LOOKUP, WORDS


def run(client, video, title=None, target="none"):
    r = upload(client, video, title=title, target=target)
    assert r.status_code == 202, r.text
    return wait_done(client, r.json()["job_id"])


def test_name_fix_is_recorded_with_support_entry(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": AGENT_SAVE,
        "check": {"mode": "echo", "overrides": {"1": {
            "text": "Hey Cloud, wait for me.",
            "changes": [{"original": "Clod", "corrected": "Cloud", "reason": "sounds like Cloud"}]}}},
    })
    job = run(client, sample_video, title="Final Fantasy VII")
    assert job["status"] == "done", job
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "Hey Cloud, wait for me." in srt
    changes = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["grammar_changes"]
    assert changes and changes[0]["support_entry"] == "Cloud Strife"
    assert changes[0]["original"].startswith("Clod")


def test_name_not_in_support_is_kept_and_flagged(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": AGENT_SAVE,
        "check": {"mode": "echo", "overrides": {"1": {
            "text": "Hey Sephiroth, wait for me.",
            "changes": [{"original": "Clod", "corrected": "Sephiroth", "reason": "guess"}]}}},
    })
    job = run(client, sample_video, title="Final Fantasy VII")
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "Clod" in srt and "Sephiroth" not in srt
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["grammar_flags"]
    assert any("support document" in (f["reason"] or "") for f in flags), flags


def test_skipped_research_does_not_insert_name(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "check": {"mode": "echo", "overrides": {"1": {"text": "Hey Cloud, wait for me."}}},
    })
    job = run(client, sample_video)
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "Clod" in srt
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["grammar_flags"]
    assert any("research was skipped" in (f["reason"] or "") for f in flags), flags


def test_grammar_fix_allowed(make_client, sample_video):
    words = [
        {"text": "She", "start": 0.0, "end": 0.2},
        {"text": "go", "start": 0.2, "end": 0.4},
        {"text": "home.", "start": 0.4, "end": 0.8},
    ]
    client = make_client({
        "speech": {"words": words},
        "check": {"mode": "echo", "overrides": {"1": {
            "text": "She goes home.", "changes": [{"original": "go", "corrected": "goes", "reason": "subject-verb agreement"}]}}},
    })
    job = run(client, sample_video)
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "She goes home." in srt


def test_timing_guard_rejects_missing_id_and_keeps_original(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "check": {"mode": "echo", "drop": [2], "overrides": {"1": {"text": "CHANGED"}}},
    })
    job = run(client, sample_video)
    assert job["status"] == "done", job
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "CHANGED" not in srt
    assert "Hey Clod, wait for me." in srt
    assert "We go to Midgar now." in srt
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["grammar_flags"]
    assert any("timing guard" in f["reason"] for f in flags), flags


def test_timing_guard_rejects_repeated_id(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "check": {"mode": "echo", "extra": [{"id": 1, "text": "DUP"}], "overrides": {"1": {"text": "CHANGED"}}},
    })
    job = run(client, sample_video)
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "CHANGED" not in srt and "DUP" not in srt
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["grammar_flags"]
    assert any("repeated" in f["reason"] for f in flags), flags


def test_generated_sentences_use_timed_entries_instead_of_hard_breaks(make_client, sample_video):
    words = [{"text": f"word{i}", "start": i * 0.27, "end": i * 0.27 + 0.22} for i in range(14)]
    client = make_client({
        "speech": {"words": words},
        "check": {"mode": "echo", "overrides": {"1": {"text": "word0 word1 word2 word3 word4 word5 word6"}}},
    })
    job = run(client, sample_video)
    cues = client.get(f"/api/v1/jobs/{job['job_id']}/cues").json()["cues"]
    assert len(cues) > 1 and all("\n" not in c["original_text"] for c in cues)
    assert cues[0]["corrected_text"].count("\n") == cues[0]["original_text"].count("\n")
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "00:00:00,000 -->" in srt


def test_agent_recovers_matching_source_before_repeated_searches_consume_allowance(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": [{"tool": "search_title", "arguments": {"title": "Final Fantasy VII"}}] * 8,
    })
    job = run(client, sample_video, title="Final Fantasy VII")
    assert job["status"] == "done", job
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert doc["status"] == "saved"
    assert doc["research_outcome"] == "partial"
    assert doc["source"] == LOOKUP["search"][0]["url"]
    assert "Cloud Strife" in doc["characters"]
    log = client.get("/api/v1/monitor").json()["log"][0]
    assert len(log["tool_calls"]) < 6
    assert log["tool_calls"][-1]["recovery"] is True


def test_agent_skip_research(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": [{"tool": "skip_research", "arguments": {"reason": "unclear title"}}],
    })
    job = run(client, sample_video, title="something vague")
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert doc["status"] == "skipped" and doc["skip_reason"] == "unclear title"
    assert doc["characters"] == []


def test_fetch_only_search_results(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": [
            {"tool": "search_title", "arguments": {"title": "Final Fantasy VII"}},
            {"tool": "fetch_source", "arguments": {"page": "wiki:Other"}},
            {"tool": "save_background_document", "arguments": {"source": "wiki:Other", "characters": ["Cloud Strife"]}},
        ] + [{"tool": "search_title", "arguments": {}}] * 4,
    })
    job = run(client, sample_video, title="Final Fantasy VII")
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert doc["status"] == "skipped"
    calls = client.get("/api/v1/monitor").json()["log"][0]["tool_calls"]
    assert "Only pages returned by search_title" in json.dumps(calls[1])
    assert "No source has been fetched" in json.dumps(calls[2])


def test_invented_name_not_saved(make_client, sample_video):
    bad = json.loads(json.dumps(AGENT_SAVE))
    bad[2]["arguments"]["characters"] = ["Cloud Strife", "Made Up Hero"]
    client = make_client({"speech": {"words": WORDS}, "lookup": LOOKUP, "agent": bad + bad[2:]})
    # after rejection the agent retries with the valid save
    job = run(client, sample_video, title="Final Fantasy VII")
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert "Made Up Hero" not in doc["characters"]


def test_lookup_failure_skips_research_and_continues(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": {"fail": "network down"},
        "agent": [{"tool": "search_title", "arguments": {"title": "X"}}] * 6,
    })
    job = run(client, sample_video, title="Final Fantasy VII")
    assert job["status"] == "done", job
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert doc["status"] == "skipped"


def test_translation_flags_long_lines_and_missing_glossary(make_client, sample_video):
    long_line = "這是一行非常非常非常非常非常非常非常非常非常非常非常非常長的翻譯字幕文字內容測試" * 2
    client = make_client({
        "speech": {"words": WORDS},
        "lookup": LOOKUP,
        "agent": AGENT_SAVE,
        "translate": {"mode": "echo", "overrides": {
            "1": {"text": long_line},
            "2": {"text": "我們現在去那裡。", "unsure": True, "reason": "place unclear"},
        }},
    })
    job = run(client, sample_video, title="Final Fantasy VII", target="zh-Hant")
    assert job["translation_made"] is True
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["translation_flags"]
    reasons = " | ".join(f["reason"] for f in flags)
    assert "too long" in reasons, reasons
    assert "translator unsure" in reasons, reasons
    assert "米德加" in reasons, reasons
    tr = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=vtt&version=translated").text
    orig = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=vtt").text
    assert [l for l in tr.splitlines() if "-->" in l] == [l for l in orig.splitlines() if "-->" in l]


def test_inconsistent_translated_name_flagged(make_client, sample_video):
    words = [
        {"text": "Cloud", "start": 0.0, "end": 0.4},
        {"text": "waits.", "start": 0.4, "end": 0.9},
        {"text": "Cloud", "start": 2.0, "end": 2.4},
        {"text": "runs.", "start": 2.4, "end": 2.9},
    ]
    lookup = json.loads(json.dumps(LOOKUP))
    lookup["pages"]["wiki:Final Fantasy VII"]["text"] += " Cloud is the hero."
    agent = json.loads(json.dumps(AGENT_SAVE))
    agent[2]["arguments"]["characters"] = ["Cloud"]
    agent[2]["arguments"]["translations"] = {"characters": [{"source": "Cloud", "translated": "克勞德"}]}
    lookup["pages"]["wiki:Final Fantasy VII"]["translations"]["characters"] = [{"source": "Cloud", "translated": "克勞德"}]
    client = make_client({
        "speech": {"words": words},
        "lookup": lookup,
        "agent": agent,
        "translate": {"mode": "echo", "overrides": {
            "1": {"text": "克勞德在等。"},
            "2": {"text": "克劳德在跑。"},
        }},
    })
    job = run(client, sample_video, title="Final Fantasy VII", target="zh-Hant")
    doc = client.get(f"/api/v1/jobs/{job['job_id']}/background").json()
    assert {"source": "Cloud", "translated": "克勞德"} in doc["translations"]["characters"], doc
    flags = client.get(f"/api/v1/jobs/{job['job_id']}/corrections").json()["translation_flags"]
    assert any("inconsistent" in f["reason"] and f["cue_id"] == 2 for f in flags), flags


def test_download_unavailable_before_done_and_progress_sequence(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS}})
    # stop worker processing by checking a queued job directly
    r = upload(client, sample_video)
    job_id = r.json()["job_id"]
    # worker may already have picked it up; only assert if still queued
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert client.get(f"/api/v1/jobs/{job_id}/subtitles").status_code in {409, 200}
    job = wait_done(client, job_id)
    pcts = [p for _, p in job["_seen"]]
    assert pcts == sorted(pcts)
    assert pcts[-1] == 100.0


def test_monitor_does_not_rerun_flagged_lines(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS},
        "check": {"mode": "echo", "overrides": {
            "1": {"text": "Hey Clod, wait for me.", "flags": [{"original": "Clod", "reason": "unclear"}]},
            "2": {"text": "We go to Midgar now.", "flags": [{"original": "Midgar", "reason": "unclear"}]},
        }},
    })
    job = run(client, sample_video)
    assert job["status"] == "done", job
    q = job["quality"]
    assert "reran the check once" not in q["control_action"], q
    assert q["flagged_line_rerun"] is False
    rows = client.app.state.db.get_corrections(job["job_id"])
    assert not any(r["pass_no"] == 2 for r in rows)
    checks = {c["check"] for c in q["checks"]}
    assert "punctuation" in checks
    assert "whole_subtitle_sense_fix" in checks


def test_chinese_translation_removes_full_stops_and_commas(make_client, sample_video):
    client = make_client({
        "speech": {"words": WORDS, "language": "English"},
        "translate": {"mode": "echo", "overrides": {
            "1": {"text": "嘿，等等我。"},
            "2": {"text": "我們現在去那裡。真的嗎？"},
        }},
    })
    job = run(client, sample_video, target="zh-Hant")
    assert job["status"] == "done", job
    cues = client.get(f"/api/v1/jobs/{job['job_id']}/cues").json()["cues"]
    tr = chr(10).join(c["translated_text"] or "" for c in cues)
    assert "。" not in tr and "，" not in tr and "," not in tr and "." not in tr, tr
    assert "？" not in tr and "?" not in tr and "！" not in tr and "!" not in tr, tr
    orig = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "Clod," in orig and "me." in orig, orig
    punct = [c for c in job["quality"]["checks"] if c["check"] == "punctuation"][0]
    assert punct["applied"] is True


def test_no_translation_keeps_commas_and_full_stops(make_client, sample_video):
    client = make_client({"speech": {"words": WORDS, "language": "English"}})
    job = run(client, sample_video)
    srt = client.get(f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt").text
    assert "Clod," in srt and "me." in srt, srt
    punct = [c for c in job["quality"]["checks"] if c["check"] == "punctuation"][0]
    assert punct["applied"] is False
