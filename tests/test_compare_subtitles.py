"""Checks for offline comparison. All fixtures are synthetic."""

import json
import re

import pytest

from tools.compare_subtitles import Cue, alignment, compare, main, read_cues


def test_ass_tags_styles_lyrics_and_commas(tmp_path):
    path = tmp_path / "ref.ass"
    path.write_text(
        "[Events]\nFormat: Layer, Start, End, Style, Text\n"
        "Comment: 0,0:00:01.00,0:00:02.00,Default,ignore\n"
        "Dialogue: 0,0:00:04.84,0:00:06.00,DefaultTop,{\\an8}Hey,\\Nthere\n"
        "Dialogue: 0,0:00:01.15,0:00:02.34,Board,street\n"
        "Dialogue: 0,0:00:03.00,0:00:04.00,Default,♫ lyrics\n",
        encoding="utf-8-sig",
    )
    ref = read_cues(path, ["board"])
    assert ref == [Cue(2, 1150, 2340, "street", "Board", True),
                   Cue(3, 3000, 4000, "♫ lyrics", "Default", True),
                   Cue(1, 4840, 6000, "Hey,\nthere", "DefaultTop")]
    result = compare(ref, [Cue(1, 4900, 5500, "HEY THERE!")])
    assert result["counts"]["dialogue"] == 1
    assert result["flags"]["Sign or song"] == 2
    assert result["flags"]["Same wording"] == 1


def test_one_to_many_and_many_to_one_with_source_and_terms():
    reference = [Cue(1, 0, 1500, "See you"), Cue(2, 1500, 2400, "later today")]
    output = [Cue(1, 100, 700, "see"), Cue(2, 710, 2100, "you tomorrow")]
    source = [Cue(1, 150, 1900, "À demain")]
    result = compare(reference, output, source, terms=["YOU", "today"])
    assert result["flags"]["Multiple outputs"] == 1
    assert result["flags"]["Shared output"] == 2
    assert result["terms"]["YOU"]["present"] == result["terms"]["today"]["different"] == 1
    assert len(result["rows"][0]["source"]) == 1
    assert result["rows"][1]["source"][0]["text"] == "À demain"


def test_edge_near_and_edition_mismatch():
    reference = [Cue(1, 1000, 2000, "Hi"), Cue(2, 6000, 6200, "Missed")]
    output = [Cue(1, 2300, 2500, "Hi"), Cue(2, 3000, 3400, "Other"), Cue(3, 7000, 7500, "Credits")]
    result = compare(reference, output, terms=["missed"])
    assert result["flags"] == {"Near only": 1, "Reference gap": 1, "Output only": 1, "Outside dialogue": 1}
    assert result["terms"]["missed"]["unaligned"] == 1
    assert result["rows"][0]["generated"][0]["id"] == 1


def test_offset_consensus_and_override():
    ref = [Cue(i, i * 3000, i * 3000 + 500, f"phrase {i}") for i in range(1, 5)]
    out = [Cue(c.id, c.start + 1800, c.end + 1800, c.text) for c in ref]
    out[-1] = Cue(4, 33000, 35000, "phrase 4")
    result = compare(ref, out)
    assert result["alignment"]["offset_ms"] == 1800
    assert result["flags"]["Overlap"] == 3
    assert alignment(ref, out[:2])["offset_ms"] == 0
    assert alignment(ref, out, 0)["offset_ms"] == 0
    assert alignment(ref, out + [out[0]])["anchors"] == 3


def test_no_duplicate_count_for_repeats_and_small_gaps():
    ref = [Cue(1, 0, 1000, "first"), Cue(2, 1000, 2000, "second")]
    out = [Cue(1, 0, 1800, "go go go go go"), Cue(2, 1800, 2000, "go")]
    src = [Cue(i + 1, i * 500, (i + 1) * 500, "走") for i in range(3)]
    report = compare(ref, out, src)
    assert report["flags"]["Repetition"] == 2
    assert report["counts"]["repeated_output"] == 1
    assert report["counts"]["repeated_source"] == 3


def test_unpaired_source_and_wording_review():
    result = compare([Cue(1, 0, 500, "Blue")], [Cue(1, 0, 500, "Grass")],
                     [Cue(1, 900, 1100, "left out")])
    assert result["flags"]["No shared characters"] == 1
    assert result["rows"][1]["flags"] == ["Source only"]
    assert result["rows"][1]["source"][0]["text"] == "left out"


def test_script_normalization_when_available():
    result = compare([Cue(1, 0, 500, "龍騎士")], [Cue(1, 0, 500, "龙骑士。")])
    if not result["chinese_folding"]:
        pytest.skip("Requires OpenCC or Windows")
    assert result["flags"]["Same wording"] == 1


def test_html_embeds_untrusted_text_as_data_only(tmp_path):
    ref = tmp_path / "x.srt"
    data = "1\n00:00:00,100 --> 00:00:01,700\n</script><script>alert(1)</script>\nline 2\n"
    ref.write_text(data, encoding="utf-8")
    main([str(ref), str(ref), "--out", str(tmp_path)])
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    report = json.loads((tmp_path / "comparison.json").read_text(encoding="utf-8"))
    assert "</script><script>" not in html
    assert report == json.loads(re.search(r'id="data">(.*?)</script>', html)[1])
    assert report["rows"][0]["reference"]["text"].endswith("\nline 2")
    assert ref.read_text(encoding="utf-8") == data


def test_invalid_intervals_fail_explicitly(tmp_path):
    path = tmp_path / "invalid.srt"
    path.write_text("1\n00:00:01,200 --> 00:00:01,200\nEmpty interval", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid interval"):
        read_cues(path)

