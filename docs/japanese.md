# Japanese subtitle processing

[OptiCue](../README.md) · [Subtitle pipeline](subtitle-quality.md) · [Regression tests](#run-the-regression-tests)

“雨” (rain) and “飴” (candy) both romanize to *ame*. A translator can produce a fluent sentence from the wrong word. OptiCue handles this ambiguity in the [generation pipeline](../app/pipeline.py) by keeping the original timings, checking proposed changes against the audio and resolving names separately.

[Language selection](../app/languages.py) enables Japanese reading support in translation and review when either language is Japanese. When the source language is unknown, OptiCue checks the dialogue for kana. The transcript and address checks below require a Japanese source.

## 1. Keep spoken words together

The shared [cue planner](../app/segmentation.py) scores possible cuts against pauses, reading width and duration. Japanese speech can arrive as a series of individually timed characters. A cut between two characters can fall inside a word.

- [Word boundary detection](../app/word_boundary.py) uses dictionary and tokenizer evidence, kana patterns and attached honorifics to protect likely words from a cut.
- When the gap is shorter than the pause threshold, a cut before a particle such as “を” or an ending such as “ます” adds four points to the boundary cost. The planner can still choose that cut if the alternatives cost more.
- After research, a unique cast reading followed by an honorific can protect a whole name. In a [segmentation test](../tests/test_linked_names.py), the planner keeps “み・さ・き・さん” together as “みさきさん” without changing the spelling.

Embedded text tracks retain their existing cue boundaries and skip speech segmentation.

## 2. Check a possible mishearing before translation

**Full** review lets the language model propose a small substitution using nearby lines. With **Audio preprocessing** enabled, the speech service can transcribe selected passages a second time. The [source reviewer](../app/source_review.py) compares the proposal with words from the same time interval.

In a [regression test](../tests/test_source_review.py), the first transcript says “雨がある” and the next line asks “一つ食べる？” (“Want to eat one?”). The model proposes replacing “雨” with “飴”.

| Second transcription | Recorded decision |
| --- | --- |
| Unavailable | Keep “雨がある” and record a review flag. |
| “飴がある” | Save “飴がある” as the corrected text. Preserve the original words and timings. |

For an ordinary speech correction, the second transcription must contain the replacement and omit the original span. The [reading comparison](../app/japanese.py) converts both spans to normalized Hepburn romanization. Each must contain at least three letters. The score is `1 − Levenshtein distance / length of the longer reading`. A score below 0.72 rules out the correction. Changes to numbers, negation or forms of address still fail validation. Personal names follow a separate verification path.

## 3. Verify names and forms of address in Chinese

With **Background research** enabled, [credit matching](../app/linked_names.py) can combine Japanese spellings, romanized readings and Chinese credits for the same work. The [name verifier](../app/name_lookup.py) checks these against dialogue after translation, even with AI double-check off.

In the [name tests](../tests/test_name_evidence.py), the dialogue and credits support “美咲” for “ミサキ”. The verifier corrects “米莎在哪裡” to “美咲在哪裡” without adding the unspoken surname “田中”. Two competing spellings for the same reading block that match.

For a [compound business name](../app/support_apply.py) such as “カフェラベンダー”, the translator can receive instructions to preserve the verified brand “LAVENDER” and translate “カフェ” into Chinese. The model still chooses the wording of the description.

Japanese “さん” conveys respect without specifying gender. The final [address check](../app/honorifics.py) runs for Traditional and Simplified Chinese even when research and AI review are off. In the [address tests](../tests/test_name_protection.py), a single “田中さん” becomes “田中先生” in the initial translation. When research identifies the character as female, the check changes the address to “田中小姐”. With missing or conflicting evidence, it keeps “田中” and flags the line. Ambiguous multiple addresses stay unchanged for review.

## Run the regression tests

From the repository root, use a Python environment with [development dependencies](../requirements-dev.txt) and FFmpeg on PATH. These tests use simulated model responses and local examples.

```sh
python -m pytest -q tests/test_source_review.py tests/test_linked_names.py tests/test_name_evidence.py tests/test_name_protection.py
```
