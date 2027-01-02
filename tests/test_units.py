from app.candidates import find_candidates
from app.cues import build_cues
from app.export import to_bilingual_srt, to_bilingual_vtt, to_srt, to_vtt
from app.languages import normalize_target, same_language
from app.phonetic import similarity, sound_similarity
from app.progress import percent_for, plan_stages
from app.support import DocumentRejected, build_document, skipped_document
from app.timing import TimingGuardError, apply_guard, check_ids, restore_line_breaks
from app.windows import make_windows
import pytest


def test_cue_builder_groups_by_sentence_and_pause():
    words = [
        {"text": "Hello", "start": 0.0, "end": 0.3},
        {"text": "Clod.", "start": 0.3, "end": 0.8},
        {"text": "Where", "start": 2.0, "end": 2.3},
        {"text": "are", "start": 2.3, "end": 2.5},
        {"text": "you?", "start": 2.5, "end": 2.9},
    ]
    cues = build_cues(words)
    assert [c["id"] for c in cues] == [1, 2]
    assert cues[0]["text"] == "Hello Clod."
    assert cues[1]["text"] == "Where are you?"
    assert cues[0]["start"] == 0.0


def test_cue_builder_times_long_lines_and_limits_length():
    words = [{"text": f"word{i}", "start": i * 0.3, "end": i * 0.3 + 0.25} for i in range(40)]
    cues = build_cues(words, max_line=20)
    assert len(cues) > 1
    for c in cues:
        assert len(c["text"]) <= 20 and "\n" not in c["text"]


def test_exports_keep_timestamps_and_line_breaks():
    cues = [{"id": 1, "start": 1.0, "end": 2.5, "corrected_text": "Line one\nLine two", "translated_text": "第一行"}]
    srt = to_srt(cues, "corrected_text")
    vtt = to_vtt(cues, "corrected_text")
    bi_srt = to_bilingual_srt(cues)
    bi_vtt = to_bilingual_vtt(cues)
    assert "00:00:01,000 --> 00:00:02,500" in srt
    assert "Line one\nLine two" in srt
    assert vtt.startswith("WEBVTT")
    assert "00:00:01.000 --> 00:00:02.500" in vtt
    assert "第一行\nLine one\nLine two" in bi_srt
    assert bi_vtt.startswith("WEBVTT") and "第一行\nLine one\nLine two" in bi_vtt


def test_sound_similarity_catches_misheard_name():
    assert sound_similarity("Clod", "Cloud") > 0.7
    assert similarity("Clod", "Cloud") >= 0.72
    assert similarity("table", "Cloud") < 0.5


def test_candidates_proposed_by_code():
    doc = {"status": "saved", "characters": ["Cloud", "Tifa (Tifa Lockhart)"], "places": [], "terms": []}
    cues = [{"id": 1, "text": "Hey Clod, wait."}, {"id": 2, "text": "Cloud is here."}]
    found = find_candidates(cues, doc)
    assert 1 in found
    assert found[1][0]["suggested"] == "Cloud"
    assert 2 not in found  # exact spelling is not a mistake
    assert find_candidates(cues, {"status": "skipped"}) == {}


def test_timing_guard_rejects_missing_and_repeated_ids():
    with pytest.raises(TimingGuardError):
        check_ids([1, 2], [1])
    with pytest.raises(TimingGuardError):
        check_ids([1, 2], [1, 1, 2])
    with pytest.raises(TimingGuardError):
        check_ids([1, 2], [1, 3])
    check_ids([1, 2], ["2", 1])


def test_timing_guard_keeps_line_breaks():
    cues = [{"id": 1, "text": "Hello Clod,\nhow are you?"}]
    out = apply_guard(cues, [{"id": 1, "text": "Hello Cloud, how are you?"}])
    assert out[1].count("\n") == 1
    assert "Cloud" in out[1]
    assert restore_line_breaks("One line", "Two\nlines") == "Two lines"


def test_progress_omits_skipped_stages_and_reaches_100():
    assert plan_stages(False, False) == ["extracting", "preprocessing", "transcribing", "double-checking"]
    assert plan_stages(True, True) == ["extracting", "preprocessing", "transcribing", "researching", "translating",
                                       "verifying-names", "double-checking"]
    stages = plan_stages(False, False)
    assert percent_for(stages, "uploaded") == 0
    assert percent_for(stages, "extracting", 1.0) == 25.0
    assert percent_for(stages, "preprocessing", 1.0) == 50.0
    assert percent_for(stages, "transcribing", 1.0) == 75.0
    assert percent_for(stages, "double-checking", 0.5) == 87.5
    assert percent_for(stages, "done") == 100.0
    assert percent_for(plan_stages(True, True), "finalizing", 1.0) == 99.9


def test_windows_include_neighbours_and_cover_each_cue_once():
    cues = [{"id": i, "text": str(i)} for i in range(1, 11)]
    wins = make_windows(cues, 4, 2)
    ids = [c["id"] for w in wins for c in w["cues"]]
    assert ids == list(range(1, 11))
    assert [c["id"] for c in wins[1]["before"]] == [3, 4]
    assert [c["id"] for c in wins[1]["after"]] == [9, 10]


def test_language_choice_normalization():
    assert normalize_target(None) == "none"
    assert normalize_target("none") == "none"
    assert normalize_target("ZH-HANT") == "zh-Hant"
    assert normalize_target("klingon") is None
    assert same_language("en", "English")
    assert same_language("zh-Hant", "Chinese")
    assert not same_language("zh-Hant", "English")
    assert not same_language("none", "English")


def _sources():
    return {
        "wiki:Example": {
            "title": "Example",
            "url": "https://en.wikipedia.org/wiki/Example",
            "text": "Cloud Strife and Tifa Lockhart, also called Tifa, travel to Midgar. Materia is used.",
            "translations": {"characters": [{"source": "Cloud Strife", "translated": "克勞德"}], "places": [], "terms": []},
        }
    }


def test_support_document_rejects_invented_names_and_keeps_empty_lists():
    doc = build_document("job_1", {
        "title": "Example", "source": "https://en.wikipedia.org/wiki/Example",
        "characters": ["Cloud Strife", "Tifa (Tifa Lockhart)"], "places": ["Midgar"], "terms": [],
    }, _sources(), "none", False)
    assert doc["terms"] == []
    assert "translations" not in doc and "target_language" not in doc
    assert doc["source"] == "https://en.wikipedia.org/wiki/Example"
    with pytest.raises(DocumentRejected):
        build_document("job_1", {"source": "wiki:Example", "characters": ["Invented Person"]}, _sources(), "none", False)


def test_support_document_translations_only_when_spelling_is_on_a_fetched_page():
    doc = build_document("job_1", {
        "source": "wiki:Example", "characters": ["Cloud Strife"], "places": [], "terms": [],
        "translations": {"characters": [
            {"source": "Cloud Strife", "translated": "克勞德"},
            {"source": "Cloud Strife", "translated": "made up"},
        ]},
    }, _sources(), "zh-Hant", True)
    assert doc["target_language"] == "zh-Hant"
    # 克勞德 is not written on this fetched page, so it is not saved as an official form.
    assert doc["translations"]["characters"] == []
    sources = _sources()
    sources["wiki:Example"]["text"] += " Cloud Strife is 克勞德."
    doc = build_document("job_1", {
        "source": "wiki:Example", "characters": ["Cloud Strife"], "places": [], "terms": [],
        "translations": {"characters": [
            {"source": "Cloud Strife", "translated": "克勞德"},
            {"source": "Cloud Strife", "translated": "made up"},
        ]},
    }, sources, "zh-Hant", True)
    assert doc["translations"]["characters"] == [{"source": "Cloud Strife", "translated": "克勞德"}]
    assert doc["translations"]["places"] == []


def test_skipped_document_shape():
    doc = skipped_document("job_2", "no reliable title")
    assert doc["status"] == "skipped"
    assert doc["characters"] == doc["places"] == doc["terms"] == []
    assert doc["skip_reason"] == "no reliable title"


def test_short_sound_key_does_not_prefer_unrelated_name():
    from app.phonetic import closeness
    assert closeness("Miga", "Midgar") > closeness("Miga", "Mako")
    assert closeness("Clod", "Cloud") >= 0.72


def test_candidates_prefer_midgar_over_mako():
    doc = {"status": "saved", "characters": ["Tifa Lockhart"], "places": ["Midgar"], "terms": ["Mako"]}
    found = find_candidates([{"id": 1, "text": "Cloud and Tifer are talking in Miga"}], doc)
    assert found[1][0]["suggested"] == "Midgar"


def test_malformed_flags_key_is_repaired():
    from app.llm import extract_json
    data = extract_json('{"cues":[{"id":8,"text":"Sephiroth is waiting","changes":[],"flags[]:[]}]}')
    assert data["cues"][0]["flags"] == []


def test_segment_boundary_splits_cues_even_when_word_times_touch():
    words = [
        {"text": "Cloud", "start": 0.0, "end": 0.2, "segment": 0, "segment_start": 0.1, "segment_end": 2.2},
        {"text": "talking", "start": 0.3, "end": 0.6, "segment": 0, "segment_start": 0.1, "segment_end": 2.2},
        {"text": "Sephiroth", "start": 0.6, "end": 0.9, "segment": 1, "segment_start": 3.1, "segment_end": 4.5},
    ]
    cues = build_cues(words)
    assert [c["text"] for c in cues] == ["Cloud talking", "Sephiroth"]
    assert cues[0]["start"] == 0.1 and cues[0]["end"] == 2.2
    assert cues[1]["start"] == 3.1
