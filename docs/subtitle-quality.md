# How subtitle generation handles difficult audio

Start with the video, the spoken and target languages and an optional title. The Windows app uses the same Python generator as the API. Settings can disable audio preprocessing, background research and AI review independently. The editor assistant runs on demand after generation. It shares the local inference lock with generation.

## What each setting changes

| Setting | Extra work | What stays active |
| --- | --- | --- |
| Audio preprocessing on (default) | Check eligible surround channels, scan for speech and retry suspected recognition errors | Standard extraction, transcription and timing checks |
| Audio preprocessing off | Skip dialogue mixing, voice detection and extra recognition passes | Standard extraction, transcription and timing checks |
| Research off | No title lookup, saved background reuse or separate name verification | Translation still has the dialogue and neighbouring lines |
| Research on | Look up a supplied or inferred title and use matching pages. Check names separately when translating | A partial result can be used and is labelled |
| Review off | No extra AI review | Speech recognition, requested translation and deterministic output checks |
| Focused | Select risky lines and provide local context around each | The report gives selected and completed counts |
| Full | Check eligible speech transcripts in context, compare translations with the source and review every line | Same timing and file checks as Focused |

An original-only job with research and review off uses no language model. An embedded track also bypasses speech recognition. Translation between languages requires the language model. Switching Chinese scripts uses a local OpenCC conversion stage with the original timing. Research and review remain independent. The pipeline uses the configured models. It does not train them.

## Embedded tracks, progress and model resources

Audio selection uses the absolute stream index from the media scan. The server rechecks the selected stream and retains its mapping during a fallback from dialogue mixing. A language override applies to recognition and cannot switch the audio track. If the service ignores a hint, the final language decision uses the available recognition evidence. Extraction reads progress and diagnostics concurrently and stops its FFmpeg process after 120 seconds without advancing media time.

FFprobe lists embedded streams. The server rechecks the selected stream and file identity at submission and when the queued job runs. If the video changes or text extraction fails, choose the file or source again. There is no automatic fallback to speech recognition. The reader limits each subtitle import to 50,000 cues and 16 MiB of decoded text. It strips formatting and flattens overlapping cues into successive intervals for the single-track editor. Jobs preserve the original timing and use the normal research, translation, review and export checks. Embedded jobs skip the speech-specific alignment checks and have no word timing file.

Audio jobs show **Audio preprocessing** between **Extract audio** and **Transcribe** only when enabled. The detector reports how much audio it has scanned. Built-in tracks start at **Read subtitles** and skip all three audio steps. Saving is a status without a separate step. The percentage estimates progress through the active stages. After three comparable runs, the app blends recent median stage shares for the same plan and review mode with the starting weights. Reviews of the full translation include a source comparison. Completed and remaining counts refer to the current pass. Retries accumulate during the current attempt. The display reaches 100% after validation and export. The percentage does not predict time remaining.

For translation and AI review, the configured window size is a maximum. Each request budgets the instructions, relevant research, neighbouring lines, input and reply. The Ollama adapter uses the current model allocation when available, consults model settings if necessary and otherwise uses a conservative estimate. Shortening a batch before dispatch does not count as a retry. The application records whether the speech service acknowledges release before language processing. The desktop can import text even when the speech service is unavailable.

## Speech and timing

1. FFprobe reads duration, picture size and channel layout. With preprocessing enabled on an unambiguous surround track with a named center channel, the service checks up to three short center samples for speech. When speech is present it mixes the center with the left and right fronts for recognition. Other inputs and failed probes use FFmpeg's normal mono mix. The service never changes the video. The extracted audio is 16 kHz mono PCM.
2. Each token keeps its time range, source chunk and timing origin. At a weak boundary, a small overlap gives the recognizer more context. The stitcher reconciles duplicated speech at the seam. It preserves repeated words at different times.
3. With preprocessing enabled, extreme repetition and unreliable timestamps trigger up to six local retries per chunk. If a loop compresses nearby speech, the retry can include that context. The client checks each result independently and keeps the original evidence in the job's local word timing file. It suppresses catastrophic repetition even if the retry fails and records gaps for review. Ordinary repetitions stay in the transcript.
4. A single planner groups timed words into phrases before translation. It scores candidate cuts together, protecting word boundaries, known names, numbers and identifiers. A punctuation mark alone is weak evidence when it falls inside a known word. A narrower portrait picture reduces the planning width. Silence and activity detection can influence the choice. New timings must be backed by source ranges.
5. Translation can reorder words, so the timing file tracks translated phrases. A long line without a reliable split point gets a width warning. On landscape or square videos, the app can rejoin speech fragments split for width when the translation fits and speech is continuous. Both tracks and their review notes stay aligned. Imported subtitles keep their own boundaries.
6. Generated lines are stored without automatic layout breaks. The preview measures rendered widths and wraps as needed. Manual line breaks, drafts, styles and explicit splits remain editor operations. The API offers measured source words to the editor, excluding ambiguous or estimated positions.
7. Final validation checks both tracks at millisecond precision, including one-token lines. It checks overlap, duration, media bounds, missing text, unresolved AI work, speed, width, script, signs, numbers and possible negation changes. SRT and VTT must parse back to the same entries before publication. Styled ASS has separate centisecond checks in the desktop app.

In **Full** mode, the model checks likely mishearings against nearby dialogue before translation. With preprocessing enabled, the speech service can also replay a few difficult passages. The app keeps the original word times and flags uncertain corrections. A completed review means the model examined the lines. It can still miss mistakes.

With preprocessing on, the CPU [Silero detector](https://github.com/daanzu/py-silero-vad-lite) also checks long gaps for missed speech. Short, padded retries must return measured words near the detected voice. A failed timing check can trigger another pass with less padding. Detection never removes audio before the first transcription. The detector runs locally with bundled weights on supported Windows and Linux x86-64 builds of CPython 3.10–3.14. The Python 3.13 container checks that the detector initializes on Linux x86-64 during the build. On platforms without the detector, standard audio mixing and pause-based loop recovery still work. Voice activity alone cannot distinguish every spoken line from singing, effects or a remote voice.

## Title and name evidence

For a new search, the model proposes a title from the title field or filename. The app checks the proposed wording against the input and can try other spellings if the search fails. It retains identifying details such as release years. Linked series and cast pages can supply missing context. Ambiguous matches stay unverified.

The app can reuse recent research for the same work and language pair. It rechecks older spellings against fresh evidence. A shared series title alone cannot establish that two films use the same names.

For [Japanese dialogue translated into Chinese](japanese.md), the app compares pronunciations with linked cast credits and dialogue. It keeps a given name short when only that name was spoken. When a business name contains a verified brand, the model can keep the brand and translate the business type into Chinese.

**Forms of address.** Japanese さん expresses respect without specifying gender. The app checks the Chinese title separately from the name, even when AI review is off. It uses evidence about the character. If the evidence is missing or conflicting, it favors a neutral address and flags uncertain cases.

The app queries Wikipedia and Wikidata when research is enabled. The configured speech and language providers process their respective input. Using a remote model endpoint will send that input to the configured provider. Keep logs, job folders, raw timings, private videos and local test outputs out of public repositories.

## Comparing an export with a reference

Run this local tool from the project root. It writes a searchable HTML report and JSON containing the supplied text. Use a separate output directory for each comparison.

~~~powershell
.\.venv\Scripts\python.exe -m tools.compare_subtitles reference.ass translated.srt --source corrected.srt --out output/qa/review
~~~

Add repeated `--term` arguments to check names and `--other-style` for a known title-card style. Inspect the timing alignment before interpreting missing lines. A timing match can contain a wrong translation, and different wording can convey the same meaning. Reference files remain separate from the generation pipeline.

## Reading a result

A job at 100% has finished the scheduled work. Check **Review recommended** for anything uncertain. The report separates incomplete model batches, unresolved names and line warnings. A warning can be a valid short exclamation or a difference between languages. Check the audio before changing that line. A missing essential stage can still fail the job.

| Local file under `DATA_DIR/jobs/<job_id>/` | Purpose |
| --- | --- |
| `word_times.json` | Speech metadata, token indexes, timing origin and assigned subtitle IDs. Spans use an inclusive start index and an exclusive end. Source edits use character offsets. |
| `monitor.json` | Final checks, coverage, phase timings, speech repairs, research metrics and recovery counts |
| `corrected.srt`, `corrected.vtt` | Original-language output |
| `translated.srt`, `translated.vtt` | Target-language output when requested and generated |
| `recovery/`, `speech-checkpoints/` | Intermediate job-local results. Completed jobs remove these temporary responses. |

On startup an interrupted running job re-enters the single worker queue. A job stopped deliberately waits for **Resume from saved work**. **Start over** lets you choose new settings for a separate job. Reuse depends on media identity, configuration and prompt content. Speech reuse also checks the extracted waveform and service identity. Empty or estimated responses are eligible for another attempt. Model responses are revalidated by the requesting stage. A cache miss costs processing time and cannot transfer another job's words. Keep only one worker per database.

## Tuning and tests

| Environment variable | Default | Purpose |
| --- | ---: | --- |
| `MAX_LINE_CHARS` | 42 | Display width budget. Wide characters generally count as two units. |
| `MAX_CUE_SECONDS` | 7 | Preferred maximum phrase duration |
| `MIN_CUE_SECONDS` | 0.5 | Inspection threshold for short entries |
| `MAX_READING_CPS` | 25 | Reading speed warning in characters per second |
| `PHRASE_PAUSE_SECONDS` | 0.7 | Pause separating spoken passages |
| `CHECK_WINDOW_SIZE` | 8 | Maximum subtitle lines per translation or review batch |
| `CHECK_CONTEXT_SIZE` | 2 | Nearby lines supplied as context |
| `MAX_AGENT_TOOL_CALLS` | 6 | Research action budget, separate from name verification |

Run the suites in the [developer checks](development.md#developer-checks). The synthetic 90-minute test exercises scheduling and timing. It does not measure real 90-minute model performance. Use a separate data directory for live quality comparisons. Record model identifiers, review settings, whether evidence was reused, per-stage time, and any lines a human would correct. Compare directly against the audio and include independent clips before claiming an accuracy improvement.
