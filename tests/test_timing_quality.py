"""Regression cases use synthetic speech. No media or viewer data is required."""

from app.cues import build_cues
from app.subtitle_monitor import assign_cue_ids


def units(text, step=0.3):
    return [dict(text=t, start=round(i * step, 3), end=round((i + 1) * step, 3)) for i, t in enumerate(text)]


def test_short_token_belongs_to_next_line_at_exact_boundary():
    ws = units(["Today", "is"], 0.08)
    cues = [dict(id=i + 1, **w) for i, w in enumerate(ws)]
    assert [x["cue_id"] for x in assign_cue_ids(ws, cues)] == [1, 2]


def test_auto_breaks_are_timed_and_do_not_touch_user_text():
    words = units("You should save the file before opening the next document.".split(), 0.34)
    cs = build_cues(words, max_line=34)
    assert len(cs) >= 2
    assert " ".join(c["text"] for c in cs) == " ".join(w["text"] for w in words)
    assert all("\n" not in c["text"] for c in cs)
    assert all(c["start"] in {w["start"] for w in words} for c in cs)


def test_single_punctuated_line_cannot_disable_duration_and_pause_rules():
    words = units(list("小朋友在公園裡面踢足球小朋友在公園裡面踢足球今天很開心。"), 0.55)
    cs = build_cues(words, max_seconds=6)
    assert max(c["end"] - c["start"] for c in cs) <= 6.001
    assert "".join(c["text"] for c in cs) == "".join(w["text"] for w in words)


def test_technical_name_and_numbers_are_not_broken():
    words = units("Please upload file.py before sending the final 15 kg parcel".split(), 0.41)
    cs = build_cues(words, max_line=17)
    assert any("15 kg" in c["text"] for c in cs)
    assert any("file.py" in c["text"] for c in cs)


def test_word_mapping_prefers_real_overlap_and_cannot_steal_the_next_word():
    c = [dict(id=2, start=0, end=1), dict(id=4, start=1, end=2)]
    w = [dict(text="a", start=0.99, end=1.07), dict(text="b", start=2, end=2.05)]
    assert [x["cue_id"] for x in assign_cue_ids(w, c)] == [4, None]


def test_prompt_boundaries_do_not_depend_on_movie_length():
    for minutes in (1, 45, 90):
        words = units(["speech"] * (minutes * 60), 1)
        cs = build_cues(words)
        assert len(assign_cue_ids(words, cs)) == len(words)
        assert all(c["end"] > c["start"] and c["end"] - c["start"] <= 7 for c in cs)
        assert all(w["cue_id"] for w in assign_cue_ids(words, cs))


def test_name_across_segment_boundary_does_not_steal_next_range():
    words = units(["Mina", "Jones.", "Welcome."], 0.6)
    for i, word in enumerate(words):
        word.update(segment=int(i > 0), segment_start=0.6 if i else 0.0, segment_end=1.8 if i else 0.6)
    first, second = build_cues(words)
    assert first["text"] == "Mina Jones."
    assert first["end"] == second["start"] == words[2]["start"]


def test_ambiguous_legacy_assignment_is_not_a_cut_point():
    words = [dict(text="ambiguous", start=0.95, end=1.05)]
    cues = [dict(id=1, start=0, end=1), dict(id=2, start=1, end=2)]
    assert assign_cue_ids(words, cues)[0]["ambiguous"]


def test_repeated_short_segments_with_reordered_punctuation_never_make_a_zero_length_entry():
    words = units(["Wait.", "Wait.", "Go!", "Go!", "There!"], 0.2)
    cs = build_cues(words)
    assert all(a["end"] <= b["start"] for a, b in zip(cs, cs[1:]))
    assert all(c["end"] > c["start"] for c in cs)
    assert sum(c["word_end"] - c["word_start"] for c in cs) == len(words)


def test_determiners_stay_with_english_nouns_when_another_cut_fits():
    words = units("Please drive the new truck to the busy market".split(), 0.35)
    cs = build_cues(words, max_line=20)
    assert all(not c["text"].endswith((" the", " to")) for c in cs)


def test_general_number_and_uncertainty_signals_cover_single_tokens():
    from app.quality import finish_cues
    from app.segmentation import Policy

    for source, target in [("-12°C", "12°C"), ("20%", "20"), ("coffee", "coffee 10")]:
        words = units([source], 1.2)
        cues = [dict(id=1, original_text=source, word_start=0, word_end=1, text=target, start=0, end=1.2)]
        checks = finish_cues(
            cues,
            words,
            translated=True,
            clean_marks=False,
            duration=2.0,
            policy=Policy(),
            target="en",
            flags=[dict(kind="grammar_flag", cue_id=1, reason="Possible ambiguity")],
        )
        reasons = [issue["reason"] for issue in checks[-1]["issues"]]
        assert "Check numbers against speech" in reasons
        assert "Possible ambiguity" in reasons


def test_name_suggestion_never_overwrites_the_rest_of_a_sentence():
    from app.pipeline import Pipeline

    pipe = Pipeline(None, None, None, None, None)
    source = "一緒に町へ行きましょう"
    cue = dict(id=1, corrected_text=source)
    document = dict(status="saved", source="source", characters=["花子"])
    record = dict(
        kind="grammar_change", cue_id=1, original=source, corrected="花子去城裡", support_entry="花子"
    )
    pipe._fix_researched_source("job_x", [cue], document, "Japanese", [record])
    assert cue["corrected_text"] == source


def test_weak_acoustic_boundary_yields_to_an_actual_pause_between_words():
    from app.speech import _assign_segments

    words = units("We have time before school starts".split(), 0.32)
    for w in words[3:]:
        w.update(start=w["start"] + 0.46, end=w["end"] + 0.46)
    _assign_segments(words, [(0, 0.3), (1.25, 2.3)])
    first, second = build_cues(words, max_line=23)
    assert first["text"] == "We have time"
    assert second["start"] == round(words[3]["start"], 3)


def test_spurious_sentence_mark_inside_lexical_unit_does_not_force_a_break():
    words = units(["この", "性。", "格", "です。"], 0.36)
    assert [c["text"] for c in build_cues(words)] == ["この性格です。"]
    assert words[1]["text"].endswith("。")
