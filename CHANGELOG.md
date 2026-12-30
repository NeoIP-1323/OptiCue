# Release notes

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
