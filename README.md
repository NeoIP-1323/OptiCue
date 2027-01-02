# OptiCue

Generate subtitles from speech, translate a built-in text track, or edit an existing subtitle file alongside the video.

In **Full** review mode, OptiCue checks for misheard words before translation. It uses nearby dialogue to identify possible errors and can transcribe the passage again to verify a correction. Optional research on Wikipedia and Wikidata helps resolve names and terms.

[**Download for Windows**](https://github.com/NeoIP-1323/OptiCue/releases/latest/download/OptiCue-Setup.exe) · [User guide](docs/user-guide.md) · [API reference](docs/api.md) · [Releases](https://github.com/NeoIP-1323/OptiCue/releases)

![OptiCue on Windows with a video drop zone, language selection, AI review modes and generation progress](docs/screenshots/generate-subtitles.jpg)

## Start here

### Windows desktop

On Windows 10 or 11 (x64), run `OptiCue-Setup.exe` and choose **Install**. Keep **Install local AI** selected for transcription and translation. Stay online during setup and allow 30 GB of free space with local AI or 2 GB for editing and built-in subtitle tools. [Installation, upgrades and removal](installer/README.md)

Advanced users can [choose another language model](docs/user-guide.md#choose-a-language-model) to suit their graphics memory, including their own GGUF file.

### Web app and API

In a [fresh checkout](docs/development.md), copy `.env.example` to `.env` and run `docker compose up --build -d`. Open the [web app](http://127.0.0.1:8001/) or [interactive API docs](http://127.0.0.1:8001/docs). Speech recognition and translation use [model services on the host](docs/development.md#model-services).

### System architecture

![The Windows client sends a local path and the browser uploads a file. FastAPI queues generation for a Python worker that calls the selected services and saves progress in SQLite and job files.](docs/architecture/OptiCue-Overview.png)

The desktop and Docker deployments each run a FastAPI service with one worker, a queue and a SQLite database. Embedded text tracks bypass speech recognition. Opening a video with a separate subtitle file in the desktop editor skips generation entirely.

## Developer guides

- [Build from source](docs/development.md) · [Run the tests](docs/development.md#developer-checks) · [Logs and recovery](docs/maintenance.md)
- [Subtitle timing and quality checks](docs/subtitle-quality.md) · [Japanese segmentation, name resolution and honorifics](docs/japanese.md)

[Third-party notices](THIRD_PARTY_NOTICES.md)
