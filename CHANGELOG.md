# Release notes

## 2.3.0

### Language model

- Advanced users can choose another translation and review model under **Advanced settings → Models**. Select one already installed in Ollama or add a single GGUF file to `models\llm`. [How to choose a model](docs/user-guide.md#choose-a-language-model)
- A resumed job keeps the model it started with. Transcription continues to use Cohere Transcribe.

### Windows

- To update from 2.1 or 2.2, close OptiCue, run the **new** [Windows installer](https://github.com/NeoIP-1323/OptiCue/releases/download/v2.3.0/OptiCue-Setup.exe) and choose **Repair**. Your settings, jobs and exports stay in place.
- Uninstall keeps GGUF files in `models\llm`.

[Compare 2.2.1 and 2.3.0](https://github.com/NeoIP-1323/OptiCue/compare/v2.2.1...v2.3.0)

## 2.2.1

### Third-party notices

- Read the [third-party notices](https://github.com/NeoIP-1323/OptiCue/blob/v2.2.1/THIRD_PARTY_NOTICES.md) for Gemma 4, Cohere Transcribe, Ollama, FFmpeg and the desktop libraries.
- Choose **Notices** after setup to read the license texts offline. Both installation options save `THIRD_PARTY_NOTICES.txt` beside `OptiCue.exe`.

### Windows

- To update from 2.1 or 2.2.0, close OptiCue, run the **new** [Windows installer](https://github.com/NeoIP-1323/OptiCue/releases/download/v2.2.1/OptiCue-Setup.exe) and choose **Repair**. Your settings, jobs and exports stay in place.
- Repair restores a missing notices file. Uninstall removes the installed copy.
- Fixed an uninstall failure when files in the private Python environment had paths longer than 260 characters.

[Compare 2.2.0 and 2.2.1](https://github.com/NeoIP-1323/OptiCue/compare/v2.2.0...v2.2.1)

## 2.2.0

### Subtitle generation

- Select **Stop generation** while a job is running. OptiCue saves completed work and waits for your decision, even after you reopen the app.
- Choose **Resume from saved work** to continue with the original file and settings. An unfinished step may run again. Choose **Start over** to change the track, language or other settings before generating a new job.

### Preview & Edit

- On Windows, drop a video and an SRT, WebVTT or ASS file together, or choose **Edit existing subtitles**. You can edit without running transcription. Reopening the same unchanged pair restores your local draft.
- Use a single track with non-overlapping cues. Some third-party ASS effects may be lost during export. Keep the original file and save an edited copy.
- AI Assistant keeps valid suggestions when a model reply is malformed. It retries unresolved lines and shows which lines still need review.

### Windows

- Closing or force-ending the last OptiCue instance stops the services it launched. Independently started services keep running.
- To update from 2.1, close OptiCue and run the **new** [Windows installer](https://github.com/NeoIP-1323/OptiCue/releases/download/v2.2.0/OptiCue-Setup.exe). Choose **Repair** to update in place. If you manage the API separately, update and restart it before launching the desktop.

[Compare 2.1.0 and 2.2.0](https://github.com/NeoIP-1323/OptiCue/compare/v2.1.0...v2.2.0)
