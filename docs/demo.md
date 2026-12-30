# OptiCue demonstration

**Five-minute walkthrough · OptiCue 2.2**

[Presentation brief](OptiCue-demo.pdf) · [Testing report](evaluation.md) · [Architecture slides](architecture/OptiCue-Maps.pptx) · [Interactive maps](architecture/OptiCue-Maps.html)

The problem to demonstrate is how to turn a video into usable subtitles without making the user manually synchronize every line. OptiCue chooses the work from the available tracks and user settings, then keeps timing information available for editing.

## Prepare before presenting

1. Download the [Windows installer](https://github.com/NeoIP-1323/OptiCue/releases/latest/download/OptiCue-Setup.exe), open `OptiCue-Setup.exe` and choose **Install** while online. The silent example works with **Install local AI** cleared. For an AI demo leave it selected and complete the downloads in advance. The [Docker web app](development.md#docker-compose) is a separate deployment.
2. Use `OptiCue-demo.mp4` beside the installer or in `%LOCALAPPDATA%\Programs\OptiCue\output\demo` after installation. For a source checkout with FFmpeg on PATH, create the same example from the project root with `python -m tools.demo_media`. Python needs only its standard library for this command. The media tool needs the libx264 and mov_text encoders.
3. For an optional live AI run, prepare a short original recording and verify the services in advance. Keep [the evaluation](evaluation.md) open in case the model computer is unavailable. The bundled example is silent and has two text tracks.
4. Close unrelated windows. Use a fresh sample job when sharing the screen to keep personal filenames, previous subtitles and local settings private.

## Walkthrough

| Time | Action | What to explain |
|---|---|---|
| 0:00–0:35 | Open [system overview](architecture/OptiCue-Maps.html). | React collects the request. Tauri sends a local file path to FastAPI. The worker records the job in SQLite. A browser uploads its file instead. |
| 0:35–1:30 | Disable **Background research** and set **AI double-check** to **Off**. Drop the sample and select **Simplified Chinese**. Choose **Traditional Chinese** as the target. | A probe found two selectable text streams. The chosen track already has timestamps. No audio extraction, speech recognition or AI inference is required. |
| 1:30–2:10 | Generate subtitles. Show the shortened plan and export a translated SRT. | OpenCC converts the Chinese script. Four cues should remain. The last one changes from **车站见。** to **車站見。** at the same time. The source file stays intact. |
| 2:10–3:10 | On Windows, drop the exported SRT and the sample video together. In **Preview & Edit**, change a line, split it and review the proposed time. Undo the split. | Imported subtitles have cue times. For a transcript with measured word times, the editor can use a matching word boundary. Export ASS for styled captions. The original output remains available. |
| 3:10–4:05 | Show the processing planner on map 2. Switch to the audio path, turn on preprocessing and compare Off, Focused and Full. | A local recognizer handles speech. The language model translates. Research can supply name evidence. Focused checks flagged lines with context. Full checks every line. Progress uses the selected stages and their estimated cost. |
| 4:05–5:00 | Show the test table and one limitation from the [report](evaluation.md). | A cue can be perfectly timed and still translate a name incorrectly. Explain why the review queue, retry logic and editor exist. |

**Browser variation.** Select the video first, set the options, then press **Start** to inspect the upload. Choose the subtitle and target in the dialog. Show the four downloads, refresh and reopen the last result. The styling and synchronized editing demonstration requires the Windows desktop.

## Evidence available on request

- In a Git checkout, use `git log --oneline -5`, `git show --stat -1` and `git status --short` to explain version control. The distribution ZIP omits the Git database.
- The [API reference](api.md) covers the subtitle service. On the running Docker instance, open [the API documentation](http://127.0.0.1:8001/docs). Show track inspection, job creation, polling and export in that order.
- Use `docker compose ps` to show service health. The [disposable smoke test](../tests/docker_smoke.py) checks container startup, uploading, processing, timestamps and downloads with simulated models.
- Explain the distinction between reconnecting to a running job and retrying a failed job. Reconnecting keeps polling the existing job. A retry checks that the input is unchanged before reusing valid checkpoints.

Reopen setup to **Repair** or **Uninstall** after closing the desktop app. Removal asks for confirmation and keeps user data.

## If something fails

| Symptom | Response |
|---|---|
| Speech service unavailable | Use the sample's built-in track or check the Cohere environment and port 8101. |
| Model unavailable | Check the configured provider and model. The sample conversion works with research and review off. |
| Lost the subtitle API connection | Choose **Retry services** in the desktop app. The same job stays selected. |
| No GPU or unreliable internet | Use the local conversion demo and show the recorded model results. If setup is unavailable, use the offline maps and brief. |
