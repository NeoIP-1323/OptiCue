# OptiCue

Generate subtitles from speech or reuse a video’s built-in text track. Translate the dialogue, then edit each line while watching the video.

![OptiCue in light mode with a video drop zone, language selectors, AI review options and a seven-stage progress bar](docs/screenshots/generate-subtitles.jpg)

[Download for Windows](#install-on-windows) · [Docker setup](#run-the-web-app-with-docker) · [Preview & Edit screenshot](docs/screenshots/preview-and-edit.jpg) · [System architecture](docs/architecture/OptiCue-Overview.png)

## Install on Windows

**Updating from 2.1?** Close OptiCue, download the new 2.2.0 installer and choose **Repair**. Keep your existing AI selection. Setup preserves your settings, jobs and exports. See [what changed](CHANGELOG.md).

1. Download **[OptiCue-Setup.exe](https://github.com/NeoIP-1323/OptiCue/releases/latest/download/OptiCue-Setup.exe)** from the [Releases page](https://github.com/NeoIP-1323/OptiCue/releases). If you received `OptiCue-Windows.zip`, extract it and open the same file.
2. Double-click **OptiCue-Setup.exe** and choose **Install**. Leave **Install local AI** on for transcription and translation. Stay online while setup downloads the components.
3. Choose **Open OptiCue**. Next time, use the desktop or Start menu shortcut.

Use 64-bit Windows 10 or 11 on an x64 PC with .NET Framework 4.8. The installer includes the compiled desktop client and service code. It sets up Python 3.13, FFmpeg and FFprobe and checks the Microsoft runtimes. You can run the desktop app without Git, Node.js, Rust or Docker.

| Setup choice | What you can do | Recommended free space |
| --- | --- | --- |
| Local AI on (default) | Transcribe speech with Cohere Transcribe, translate and review with Ollama and Gemma 4, or use built-in subtitles | 30 GB |
| Local AI off | Read embedded text, convert Chinese scripts, preview, edit and export | 2 GB |

The EXE is an online installer. Model weights and Python packages download separately. Shared models already on the PC can be reused. Setup selects NVIDIA CUDA on compatible systems and a CPU build elsewhere. CPU transcription may be slow. [Installation details and troubleshooting](installer/README.md)

**Try the sample.** Drop `OptiCue-demo.mp4` from the Windows ZIP into the app. A second copy is in `%LOCALAPPDATA%\Programs\OptiCue\output\demo`. Choose the Simplified Chinese track, translate to Traditional Chinese, turn background research and AI double-check off and select **Generate subtitles**. This example needs no AI models.

**Repair or remove.** Close OptiCue and run the same installer again. Choose **Repair** to restore components or add AI. Choose **Uninstall** and confirm to remove OptiCue. Existing jobs, settings, exports and shared model caches stay on the PC. You can also open setup through Windows **Installed apps**.

## Ways to run OptiCue

| Workflow | How to open it | Storage |
| --- | --- | --- |
| Windows desktop | Choose **OptiCue** in the Start menu or on the desktop | Project `data/`, plus editor drafts in the local WebView profile |
| Docker web app | Run Compose and open [127.0.0.1:8001](http://127.0.0.1:8001/) | Compose volume `subtitle-data` mounted at `/data` |
| Standalone Python web app | Start Uvicorn and open [127.0.0.1:8000](http://127.0.0.1:8000/) | `DATA_DIR`, normally `./data` |

The desktop sends a local path to its own API on port 8000. The web app accepts file uploads. Start only one worker against any given database. See [maintenance and recovery](docs/maintenance.md) for logs, storage and troubleshooting.

## Start here

- **For the architecture**, open the [editable PowerPoint](docs/architecture/OptiCue-Maps.pptx), [PDF](docs/architecture/OptiCue-Maps.pdf) or [interactive maps](docs/architecture/OptiCue-Maps.html). Download the HTML file to use its planner.
- **For a classroom demonstration**, follow the [walkthrough](docs/demo.md). Its first example uses embedded text, works without a model or GPU and needs no private media.
- **For assessment**, open the [two-page presentation brief](docs/OptiCue-demo.pdf), [testing report](docs/evaluation.md) and [measurements](docs/evaluation.csv).
- **For a Git checkout**, use the [Download for Windows](#install-on-windows) or [Docker setup](#run-the-web-app-with-docker). Git excludes executables, local configuration, media and job databases.

## Python requirements

The reference Windows setup uses CPython 3.13. Choose the list for the process you are setting up.

| File | Environment | Contents |
| --- | --- | --- |
| [requirements.txt](requirements.txt) | Subtitle API and worker in `.venv` | FastAPI, validation, HTTP, text processing, voice activity detection and the Windows fallback's drag-and-drop library |
| [requirements-dev.txt](requirements-dev.txt) | Development in `.venv` | The entire API list plus pytest. Python tests use simulated model responses by default. |
| [requirements-speech.txt](requirements-speech.txt) | Standalone Cohere speech service on port 8101 | FastAPI, PyTorch, Torchaudio, Transformers and audio decoding. Use an isolated environment for this list. |

The speech server transcribes audio. Jobs using built-in text tracks skip it. FFmpeg, Ollama, model weights, Node and Rust are managed separately. The desktop uses [package-lock.json](desktop/package-lock.json) and [Cargo.lock](desktop/src-tauri/Cargo.lock).

Install Cohere and Qwen in separate virtual environments. They require different versions of Transformers. See the [environment notes](docs/maintenance.md#speech-environments).

## Windows desktop

This section is for developers building from source. To use the app, follow [Install on Windows](#install-on-windows). To build the release installer, see the [packaging guide](installer/README.md#build-from-source).

The native desktop uses Tauri, React and TypeScript. Keep the executable beside the project files. The optional Windows shortcut can point to the root executable. `OptiCue.bat` is an optional shortcut for developers with an existing build or Python environment. It is excluded from the installer.

### Fresh checkout

Install CPython 3.13, FFmpeg and FFprobe. Add the media tools to PATH or put them in `ffmpeg\bin` inside the project. Building the desktop requires Node.js LTS, Rust stable for MSVC, the Visual Studio C++ build tools and WebView2. In PowerShell, run these commands from the project root. Skip the build and copy steps if the supplied folder already contains a matching `OptiCue.exe`.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
Set-Location desktop
npm.cmd ci
npm.cmd run tauri -- build --no-bundle
Set-Location ..
Copy-Item -LiteralPath desktop\src-tauri\target\release\opticue-desktop.exe -Destination OptiCue.exe
.\OptiCue.exe
```

For audio, install [Cohere](#cohere-on-a-fresh-machine). For local translation, install Ollama and run `ollama pull gemma4:12b` or select another installed model in `.env`. The first model download requires internet access. Confirm the selected services under **Local services** before the presentation. Plain embedded export and Chinese script conversion can run without either model with research and AI review off.

### Service discovery

The desktop reuses responding services. To start missing ones, it checks these locations. Explicit overrides are Windows environment variables, set before launching the app. They can be absolute or relative to the project root. They are separate from the API settings in `.env`.

| Tool | Default search | Optional override |
|---|---|---|
| Cohere Python | `.venv-cohere\Scripts`, then the existing `%USERPROFILE%\cohere-transcribe-test\.venv\Scripts` installation | `OPTICUE_COHERE_PYTHON` points to the interpreter |
| Ollama | `ollama\ollama.exe` inside an installed copy, then `%LOCALAPPDATA%\Programs\Ollama`, then PATH | `OPTICUE_OLLAMA_EXE` points to the executable |
| FFmpeg and FFprobe | `ffmpeg\bin` inside the project, PATH, then `C:\ffmpeg\bin` | `OPTICUE_FFMPEG_BIN` points to a folder containing both executables |

A translation request checks the configured model inventory before queueing. A chat-only provider without a model catalogue can still fail at inference. If a running job loses its connection, **Retry services** checks the backends while the app continues polling the same job. **Retry from saved work** applies to a failed job instead.

### Using subtitles already in the video

The Windows app checks for subtitle tracks when you drop or choose a file. The browser version checks after you press **Start** so it can inspect the upload once. A file without subtitle tracks follows the usual audio workflow.

- Confirm a single track or choose among the available tracks. **Transcribe audio** uses the original workflow. On Windows, click the track name under **Generate subtitles** to change the source before generation.
- The source field displays the language from the subtitle metadata. Select a language yourself when the track is unlabelled. Choose **No translation** to keep only the source language.
- Selecting a track skips audio extraction, preprocessing and speech recognition. Background research, translation, name checks and review follow the usual settings. The progress bar only shows scheduled stages.
- The reader supports text tracks including SubRip, ASS/SSA, WebVTT and MP4 timed text. It imports dialogue and timing. Embedded styling is discarded and simultaneous lines share an interval. Forced tracks may contain only signs or short passages. Image-based subtitles such as PGS and VobSub need OCR and are unavailable for text import. Burned-in text is part of the picture.
- Imported subtitles have cue times only. When splitting in Preview & Edit, confirm the time with the slider or playhead. Track selection never modifies the source video.

### Choosing audio and spoken language

For a video with several soundtracks, the Windows app shows a two-column picker when you drop the file. If the video also has subtitles, choose **Transcribe audio** first. Select a track on the left. The right side suggests its language from the metadata or uses **Auto-detect** for an unlabelled track. Correct a bad label without changing the audio. Open **Spoken language** again to switch tracks or languages before generation. Each track remembers its own correction while that file stays selected.

The track selects the recording. The language is a hint to speech recognition. The app warns when the connected speech model cannot use a specific hint. You can still use that language as a translation target. Preview uses the selected native soundtrack when available. For unsupported track switching it can play the extracted dialogue mix from the local job folder.

Choose **Traditional Chinese** or **Simplified Chinese** to convert an existing Chinese track locally using OpenCC. The converted output shares timing with the source. Conversion itself needs no language model. Optional research and AI double-check still follow your settings.

### Generation settings

Open the gear at the top right, next to **Local services**, to control audio preprocessing and background research. Both start on. The app remembers preferences on this computer. Starting a job saves its processing choices, so changing preferences later only affects future jobs.

- **Audio preprocessing** checks for missed speech and can emphasize dialogue on supported surround tracks. Turn it off for clean audio to skip the extra scans and recognition retries. Choosing built-in subtitles skips this step and keeps your preference for the next video.
- **Background research** uses a title or filename to look for names and terms. During translation, verified target-language names get a separate pass even with double-checking off. Turn off research to skip both online lookups and background reuse for this job.
- Choose **AI double-check** beside **Generate subtitles**. **Off** skips AI review and keeps timing and layout checks. **Focused** (the default) reviews flagged lines with nearby dialogue. **Full** reviews every line and takes longer. The desktop progress bar shows the selected review step or removes it when you choose **Off**.
- For a quick transcript, choose **No translation** and turn off **Background research** and **AI double-check**. Only the audio workflow runs speech recognition. Neither path needs language-model inference with these settings. The launcher's service checks may still see Ollama running.

**Advanced settings** has five sections. Appearance applies to both windows. Processing controls language selection memory, job details and model cleanup. The optional cleanup only requests unloading a model used during generation on a local Ollama server started by this app. Speech releases its models before language processing. The Export section chooses the format and location for an explicit export. When a file already exists, the app opens Save As. Notifications are subject to Windows notification and sound settings. Diagnostics can check services, open the log folder and copy a brief summary that omits file paths and subtitle text.

### Stopping a generation

While generating subtitles, select the round **■ Stop generation** button beside **Generating subtitles…**. In the browser it appears beside **Progress**. The control disappears once the job ends. Your source file stays unchanged. The last stopped job remains available when you reopen OptiCue.

- **Resume from saved work** uses the original settings and reuses completed checkpoints. An interrupted step may run again. Keep the original media in place.
- **Start over** returns to setup so you can correct the language, track or other settings. Check your choices and select **Generate subtitles** to start a separate job. Starting a new job replaces the previous job reminder.

### Returning to your work

The desktop remembers the most recent job and its local media path on this device. An active job reconnects when the service is ready. Choose **Reopen** to return to a completed result and saved drafts. If the file is offline, saved subtitles can still be exported. After a failure, **Retry from saved work** rechecks the source, keeps the original options and reuses compatible checkpoints. Changes to the input require a new generation. Older installations did not record the information required for this feature.

### Preview and editing

**Already have subtitles?** On Windows, drop the media and one SRT, VTT or ASS file together, or choose **Edit existing subtitles** below the drop area. If you already selected a video, you only need to add the subtitle file. This opens **Preview & Edit** directly and skips generation. Reopening the same unchanged pair restores the local draft. Export defaults to a separate file with `_edited` in the name.

Use a subtitle file up to 16 MiB, encoded as UTF-8 or UTF-16 with a byte order mark. Cues must have valid timings and cannot overlap. The editor supports OptiCue's ASS styles. Some effects from other subtitle editors may be lost on export, so keep your original copy.

In **Subtitle lines**, choose **Needs review** to see flagged lines and the reason for each warning. Move between issues, listen, edit and choose **Mark reviewed**. The **Reviewed** filter lets you reopen a line. Marks stay local to this job and apply to every split part of the original line. The report keeps the original diagnostics and checks required spellings against the final text.

After generation, choose **Subtitle files → Preview & Edit**. The generator stays open in its own window. Select an original or translated track in the editor header. Text edits, splits and appearance are saved locally per job and track. The generated files remain available through the API.

- Open **Aa Style** beside **Subtitle lines**. Apply a change to **All subtitles** or **Selected line**. Changes to one property across the track preserve other individual settings.
- Place the cursor between words and click **Split at cursor** or press **Ctrl+Enter**. A matching source word supplies the new line's start time. For a translation, an unmatched edit or a job without word timings, adjust the estimated boundary with the slider or **Use playhead**, then **Confirm split**. **Undo split** merges the most recent pair on this track, keeping text edited after the cut.
- Choose **ASS · Styled** to export the appearance. The player needs ASS support and the chosen fonts. Some players support only the outline when both outline and background are enabled. SRT and VTT exports contain text and timing only.
- Open **AI Assistant** beside **Aa Style**. Give a correction such as “Hikari is a train here. Use 光號 for the train name.” Choose the whole active track, one line or a time range. Manually edited lines and splits are protected by default. Click a time to preview, then apply selected changes or opt into automatic application. Undo is available for the latest assistant update in the current editing session.
- The assistant uses the configured language model, your instructions, the current draft and any saved job context. Imported subtitles have no previous job context. It does not repeat transcription or web research. Cancelling an assistant review discards pending suggestions and waits for the current batch to return. Generation and assistant batches share one model lock. Wait for active generation to finish before requesting edits.
- If the model returns an unusable edit, the assistant keeps valid suggestions and retries only unresolved lines, up to three review passes per line. The last pass checks each remaining line separately. Skipped lines stay unchanged and the editor shows their line numbers. If the service stops responding, you can review the suggestions collected so far even when automatic application was selected. Pending suggestions stay in the open editor until you apply or discard them.

## Run the web app with Docker

Use Docker Desktop in Linux container mode with a recent Compose v2 or v5. The image includes the web interface, API, worker and FFmpeg. The speech server and Ollama stay on the host. Keep the speech server available for audio jobs and Ollama available for translation, research or AI review.

From the project root in PowerShell, use the following commands. The explicit speech override selects the same Cohere service as the current desktop even if an older `.env` still names Qwen on 8100.

```powershell
if (!(Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
$env:DOCKER_SPEECH_URL = "http://host.docker.internal:8101"
docker compose config --quiet
docker compose up --build --detach --wait
docker compose logs --tail 50 subtitle-api
```

If the desktop is closed, start the speech service in its own terminal using the project root as the working directory. Start the installed Ollama application if needed.

```powershell
.\.venv-cohere\Scripts\python.exe -m speech_server.cohere_server
```

- Set `DOCKER_SPEECH_URL` to `http://host.docker.internal:8100` for a running Qwen server. `DOCKER_OLLAMA_URL` and `DOCKER_OPENAI_BASE_URL` are also available. Without overrides the container maps configured loopback hosts to `host.docker.internal` and retains the configured ports. Other hosts are unchanged.
- The default web address is local to this PC. To keep the old web URL when the native API is stopped, set `$env:SUBTITLE_HTTP_PORT = "8000"` before starting Compose.
- Use `docker compose down` to stop the stack and keep its volume. The first start on a legacy volume may update ownership of app-written files. Read the [volume notes](docs/maintenance.md#docker-storage) before upgrading a shared installation.
- A healthy API means the HTTP process is responding. Verify speech and model availability separately.

## Standalone API and speech services

Install FFmpeg and add its bin directory to PATH. Run the following from the project root. On a new checkout, first create `.venv` with `py -3.13 -m venv .venv`. Skip installation when using an already configured environment for an active job.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
$env:SPEECH_URL = "http://127.0.0.1:8101"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

For an API-only setup, configure the model provider and the installed model name in `.env`. The standalone API accepts `LLM_PROVIDER=ollama` or an OpenAI-compatible server with `LLM_PROVIDER=openai`. Store keys in the local configuration only.

### Cohere on a fresh machine

For a **new** environment on a Windows machine matching the tested NVIDIA CUDA 12.8 setup, install the PyTorch pair first. On a CPU-only PC, replace `cu128` in the command below with `cpu`. The speech service selects the device automatically. Use `COHERE_SPEECH_DEVICE` to explicitly select a compatible device. Start from the repository root. The speech server loads model weights on the first transcription request.

```powershell
py -3.13 -m venv .venv-cohere
.\.venv-cohere\Scripts\python.exe -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
.\.venv-cohere\Scripts\python.exe -m pip install -r requirements-speech.txt
.\.venv-cohere\Scripts\python.exe -m pip check
.\.venv-cohere\Scripts\python.exe -m speech_server.cohere_server
```

The last command runs the service manually for the standalone API or Docker. For normal desktop use you can skip that command and let OptiCue start the installed interpreter on port 8101. Keep one instance per port.

### Optional Qwen service

The alternative [Qwen server](speech_server/server.py) uses `qwen-asr==0.0.6` and Transformers 4.57.6. The Cohere list targets Transformers 5.27.1. To run Qwen on a fresh checkout, create an independent environment and install a matched PyTorch and Torchaudio pair for the device first.

```powershell
py -3.13 -m venv .venv-qwen
.\.venv-qwen\Scripts\python.exe -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv-qwen\Scripts\python.exe -m pip install qwen-asr==0.0.6 soundfile==0.14.0 fastapi==0.169.0 uvicorn==0.58.0 python-multipart==0.0.37
.\.venv-qwen\Scripts\python.exe -m pip check
.\.venv-qwen\Scripts\python.exe -m speech_server.server
```

The example uses CPU execution. Set `SPEECH_URL=http://127.0.0.1:8100` for the standalone API before starting it. The desktop launchers select Cohere independently.

## API

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/api/v1/subtitle-tracks` | Inspect a localhost-only `local_path` or multipart `file`. Returns subtitle and audio tracks, absolute stream indexes and a shared file fingerprint. Browser uploads also return a single-use `upload_token` that expires after 15 minutes. |
| POST | `/api/v1/jobs` | Supply one of `local_path`, `file` or `upload_token`. For a confirmed text track, send `subtitle_stream` and `subtitle_fingerprint` from inspection. To transcribe a selected soundtrack, send its absolute `audio_stream` and the scan's fingerprint as `audio_fingerprint`. The subtitle and audio selections are mutually exclusive. Optional settings include `title`, `spoken_language`, `target_language`, `audio_preprocessing`, `research_enabled`, `review_mode` and `release_models`. |
| GET | `/api/v1/jobs` | Recent jobs. |
| POST | `/api/v1/jobs/{job_id}/cancel` | Stop a queued or running job. Returns the job with status `cancelled`. Repeating the request is safe. Completed and failed jobs return 409. Desktop jobs require a local request. |
| POST | `/api/v1/jobs/{job_id}/retry` | Resume a stopped or failed job with verified media and its saved options. Reject duplicate requests and changed inputs. |
| POST | `/api/v1/jobs/{job_id}/reconnect` | Local desktop only. Verify the saved `local_path` and return the job and media availability. |
| GET | `/api/v1/jobs/{job_id}` | Stage, progress, language decisions, checks and downloads. |
| GET | `/api/v1/jobs/{job_id}/background` | Saved research or the reason it was skipped. |
| GET | `/api/v1/jobs/{job_id}/corrections` | Changes and review flags. |
| GET | `/api/v1/jobs/{job_id}/cues` | Timed lines. Add `?include_words=true` for available source word timings. |
| POST | `/api/v1/jobs/{job_id}/suggestion` | Local AI suggestion for a completed job's selected line. |
| POST | `/api/v1/jobs/{job_id}/assistant` | Local editor request with `version`, `instruction` and `lines`. Returns `changes` for up to eight editable lines plus four context lines. Recovery responses can include `retry_count`, `skipped_ids` and `interrupted`. |
| POST | `/api/v1/editor/assistant` | Same local assistant for an imported track. Uses `version=original` and the submitted lines without creating a generation job. |
| GET | `/api/v1/jobs/{job_id}/subtitles` | Generated SRT or VTT via `format` and `version`. Local editor changes and ASS export are handled by the desktop. |
| GET | `/api/v1/monitor` | Job quality records and actions. |
| GET | `/api/v1/health` | API readiness and backend configuration status. |
| GET | `/api/v1/languages` | Language choices and `speech_hints` reported by the connected service. A null list means capabilities are unknown. |

## Progress and review

See [subtitle quality and recovery](docs/subtitle-quality.md) for how the app checks titles, names, forms of address and timing, and how it resumes interrupted jobs.

Audio jobs start with **Extract audio → Audio preprocessing → Transcribe**. Turning preprocessing off removes the middle step. Built-in tracks start with **Read subtitles**. Both workflows add only the scheduled research, translation, name verification and review steps. The percentage uses estimated effort for the active steps and adapts to comparable local runs. Saving and validation finish before 100% appears. The API exposes the actual plan, current detail, research summary and any failed stage. The final quality record marks outstanding issues for review. See [the pipeline](app/pipeline.py) and [progress calculation](app/progress.py).

API callers can send `review_mode=off`, `focused` or `full`. Older callers that omit the field retain full review. Research defaults to enabled. The optional `release_models` flag is accepted only for local cleanup. Existing databases gain additional job columns on first start. Restart any old API process before opening the updated desktop app.

## Demonstrating Git and Docker

See the [cleanup review](docs/maintenance.md#cleanup-review) for guidance on build caches, local data and backups.

In the project root, inspect local history and review the most recent change. The final command lists the rule that keeps each private or generated file out of version control.

```powershell
git status --short --branch
git log --oneline -5
git show --stat -1
git check-ignore -v .env data/subtitle.db logs/api.log OptiCue.exe
```

For a Docker demonstration, start Docker Desktop in Linux container mode. The first two commands validate configuration and build instructions. The third builds a disposable stack, uploads synthetic audio, tests the worker and downloads SRT and VTT files. It uses test backends and a temporary named volume, so it does not need the GPU or access the desktop database.

```powershell
docker compose config --quiet
docker build --check .
.\.venv\Scripts\python.exe tests\docker_smoke.py
```

For the persistent web app, use [Run the web app with Docker](#run-the-web-app-with-docker). With the stack running, show `docker compose ps` and [the container's API documentation](http://127.0.0.1:8001/docs). Run `docker compose down` to stop that stack without deleting its subtitle volume.

## Developer checks

Run in PowerShell with FFmpeg available. The Python suite uses temporary data and fake model backends. One optional Wikipedia test skips when the network is unavailable. The Docker check builds a temporary Compose project and exercises a synthetic upload with fake models.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe tests\docker_smoke.py
Set-Location desktop
npm.cmd ci
npm.cmd test
npm.cmd run build
cargo.exe test --locked --manifest-path src-tauri/Cargo.toml --lib
npm.cmd run tauri -- build --no-bundle
```

The Windows build requires Node.js, current stable Rust with the MSVC toolchain, WebView2 and the Visual Studio C++ build tools. The release output is `desktop/src-tauri/target/release/opticue-desktop.exe`. Close OptiCue and back up the root executable before copying the release build to `OptiCue.exe`. The shortcut prefers the root copy.
