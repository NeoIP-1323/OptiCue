# OptiCue testing report

**ITP4258 subject project · Windows desktop and Docker web app**

All 13 measured model jobs completed. Every exported cue had positive duration. There were no adjacent overlaps or unassigned speech tokens in these runs. A translated question was awkward across two cues, even though its timestamps matched. The main remaining evaluation task is to check meaning on independent natural recordings.

[Measurements for all 13 jobs](evaluation.csv) · [Run the demo](demo.md) · [Pipeline and review logic](subtitle-quality.md)

## Windows installer verification · 2.1.0

The Windows test harness ran the same installation and removal engine in a separate profile. It used isolated shortcuts and a test registration entry. A fresh CPython 3.13.18 environment, the API and FFmpeg processed the two-track sample. Both SRT and WebVTT contained the four expected Traditional Chinese cues. Adding local AI installed the matching PyTorch CUDA wheels. The resulting speech service transcribed a short English recording with 13 timed words. The PC already had WebView2, the Visual C++ runtime, an Ollama executable and cached model weights. This run did not measure a complete first download on a new PC.

Reopening setup offered Repair and Uninstall. Repair restored a damaged stylesheet. Removing the test installation deleted the private runtimes, application and test registration. The configuration, saved job database and a sample draft remained byte-for-byte identical. See [Windows setup](../installer/README.md) for the repeatable checks.

This release passed 551 offline Python tests plus the live Wikipedia check, 108 frontend tests and 17 Rust tests (677 in total). The original measurements below refer to the earlier service evaluation.

## What was tested

A local clone was built on the development PC, with a fresh Python environment for the API tests and an npm clean install. The Windows build used the existing compiler toolchain and cached Cargo dependencies. The Docker check built its own image, network and temporary data volume. This verifies a fresh source checkout on this computer. A second physical computer and an offline first installation have not been tested.

| Check | Result | Evidence and scope |
|---|---:|---|
| Python API and pipeline | 530 passed | Local test suite including media, timing, retry, discovery and preflight checks. Model responses are simulated in unit tests. |
| Live Wikipedia | 1 passed | The [integration test](../tests/test_clients.py) separately searched and fetched information for a known public title. |
| React and TypeScript | 108 passed | 17 Vitest files including selection, settings, editing and service states. |
| Rust | 17 passed | Release-mode tests for the desktop bridge, service management, file handling and preview. |
| **Automated test total** | **656 passed** | The additional checks below are separate from this total. |
| Windows release | Passed | TypeScript, Vite and Tauri compiled. Windows product name and all six embedded icon sizes were checked. |
| Docker build and smoke test | Passed | Compose validated, the build check returned no warnings and the disposable service processed an upload, exposed word times and returned SRT and VTT. The smoke test uses simulated AI providers. |
| Interactive architecture planner | Passed | 144 option combinations matched the backend's planned stages and initial weights. |

The Python run emitted warnings, including a deprecation warning related to the test client. Keep checking the pinned dependencies when upgrading. [Reproduction commands](development.md#developer-checks) and [Docker smoke test](../tests/docker_smoke.py).

## Local model evaluation

**Conditions.** Cohere Transcribe 2.0 ran locally on an NVIDIA GeForce RTX 4070 Ti SUPER. Gemma 4 12B ran through local Ollama on the four translation jobs, with Focused review and Traditional Chinese as the target. Spoken language was set explicitly. Research was off to keep these trials independent of internet searches. Trial data used separate databases and no saved production results. Reported wall times include submission, model loading where needed and polling, so individual timings vary with warm-up and workload.

### English recognition

Five original English scripts were rendered with installed Windows speech voices as controlled inputs to the real recognizer. They were authored for this evaluation and had no role in model training. The scoring reference is the original script. For each script, one run with preprocessing on counts toward the total. Other versions of the same script are recorded separately.

| Input | Reference words | Word edits | Wall time |
|---|---:|---:|---:|
| A · ordinary sentences | 72 | 0 | 26.3 s |
| B · station announcement with pink noise | 44 | 0 | 7.3 s |
| C · dialogue with alternating voices | 47 | 0 | 9.5 s |
| D · people and place names, including translation | 39 | 0 | 13.4 s |
| E · faster instructions, including translation | 41 | 0 | 9.8 s |
| **Distinct scripts** | **243** | **0** | |

Word error rate divides the minimum insertions, deletions and substitutions by the reference word count. The comparison joined the source SRT text in playback order, lowercased it and extracted English letter sequences. This excludes punctuation, case and line breaks. The resulting 0% word error rate applies only to these short synthetic examples. It says little about accents, overlapping dialogue, song lyrics, natural speech or translation quality.

**Preprocessing comparison.** The same noisy recordings of A and B ran with preprocessing off and on. Both conditions returned zero word edits on both files. That comparison shows no measurable improvement on these samples. Different startup costs make the timings unsuitable for comparing speed. A separate run of script A used alternating voices and also returned zero edits.

**Translation spot check.** The names in D stayed consistent, with Oxford and Manchester rendered in Chinese. In A, the question about workshop registration repeated the question across two translated cues. The generated output still needs a language review even when the original words match. This is a qualitative review of examples. No independent human translation score was collected.

### Japanese dialogue and stress tests

| Workload | Result | Interpretation |
|---|---|---|
| 45 seconds of Japanese film audio, 24:48–25:33, first 5.1 mix, transcript only | 21 cues in 7.3 s | No preprocessing or AI review. |
| Same excerpt, preprocessing and Focused translation | 17 cues per track in 24.7 s | Every source and translated time interval matched. All 18 reference cues wholly inside the excerpt had some overlap with output. The job flagged review. |
| 45 minutes of looped synthetic English, preprocessing on | 45 chunks, 5,369 speech tokens and 969 cues in 113.5 s | Speech-only stress test. No language-model translation, title research or review. |

The Japanese excerpt came from a previously studied film. The creator's reference track was consulted for evaluation only. A reference cue counts as covered if its intersection with a generated interval has positive duration. Even a small overlap counts, so 18/18 is a timing coverage result. It cannot prove translation correctness or exact synchronization. The two Japanese runs changed multiple settings.

The long test repeated the alternating-voice version of A. It checks chunk continuity, progress and export under a long workload. It cannot predict end-to-end performance on a 45-minute movie. Total GPU memory use was not isolated from other processes.

### Earlier checks on natural material

Earlier development testing included a 200-second Japanese clip with automatic speech detection, research and Full review. The run took 218 seconds, yielded 74 cues on each track and preserved assignments for 542 tokens. Ten name or term mentions still needed review. A separate targeted replay on another film matched all 12 changed spellings to overlapping reference lines, with 113 of 169 mentions still unresolved. These are earlier, targeted observations. Neither counts as an independent film-wide accuracy test.

## Usability checks

| User concern | Automated exercise | Outcome |
|---|---|---|
| Choosing a subtitle track can be confusing. | In a browser, upload the original two-track demo, choose Simplified Chinese and convert to Traditional Chinese. | The selector displayed each language once. The plan contained reading and conversion only. |
| Users need to recover their output. | Download the original and converted SRT and VTT files, refresh the page and reopen. | All four downloads contained the expected four cues at the same timestamps. Reopening restored the result. |
| The form must fit different windows. | Exercise the web workflow at 1280 × 840 and 375 × 812. | No horizontal overflow or JavaScript exceptions in either test. |
| Generation should explain an unavailable model. | Run the actual React interface in a headless browser with a simulated desktop bridge. | The missing-model state prevented translation. The progress section showed a waiting state. Restoring the service enabled generation. |
| Losing a connection should not duplicate work. | Simulate an outage at 24% and select **Retry services**. | Progress returned at 55%. One submission, three polls, the same job ID. |

The web check used a real isolated API, FFmpeg and OpenCC with simulated model backends. The desktop check simulated the native bridge. These are workflow tests based on prior user feedback. No participant study was conducted.

## Limits and next experiment

Use several new consented natural recordings with independent transcripts and a bilingual reviewer. Hold the model, machine and clip constant while changing one option at a time. Record misses, wrong names, meaning errors and manual edits per 100 lines. Compare warm and cold timing separately. Keep private media, verbatim film subtitles and local logs outside the submission.
