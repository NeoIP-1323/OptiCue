# Running OptiCue from source

[Overview](../README.md) · [Docker](#docker-compose) · [Standalone API](#standalone-api) · [Windows desktop](#windows-desktop) · [Model services](#model-services) · [Tests](#developer-checks)

Choose one way to run the subtitle service. The Windows application starts its own API. Docker Compose runs an independent instance, with a separate database and job files. For desktop installation without a compiler, use the [Windows installer](../installer/README.md).

```sh
git clone https://github.com/NeoIP-1323/OptiCue.git
cd OptiCue
```

Run the examples from the repository root. Commands that use Windows paths assume PowerShell.

## Docker Compose

Use Docker with Linux containers and a current Compose plugin. The image includes the browser client, FastAPI, one queue worker and FFmpeg. On a fresh checkout, copy `.env.example` to `.env`. This sets `LLM_MODEL=gemma4:12b` and selects Cohere for speech. Keep any existing configuration when updating. You can start the web app without downloading AI models.

```sh
docker compose config --quiet
docker compose up --build --detach --wait
docker compose ps
```

Open the [web app](http://127.0.0.1:8001/) or [interactive API documentation](http://127.0.0.1:8001/docs). The [API example](api.md#extract-a-subtitle-track) exercises the worker with a video containing text tracks. A healthy container confirms that the HTTP service responds. Speech, translation and AI review depend on [model services](#model-services) outside the container.

Compose maps `127.0.0.1:8001` to port `8000` in the container. Use `SUBTITLE_HTTP_PORT` to change the host port. The [entrypoint](../docker/entrypoint.py) maps loopback model URLs to `host.docker.internal` and preserves their ports. Override individual endpoints with `DOCKER_SPEECH_URL`, `DOCKER_OLLAMA_URL` or `DOCKER_OPENAI_BASE_URL`. For example, set `DOCKER_SPEECH_URL=http://host.docker.internal:8100` in `.env` for a host running Qwen. Rerun `docker compose up -d` after changing configuration.

Use `docker compose logs --tail 50 subtitle-api` to inspect startup. Stop the service with `docker compose down`. The `subtitle-data` volume retains jobs under `/data`. See [Docker storage](maintenance.md#docker-storage) before migrating a volume.

## Python environment

For the standalone API or a Windows build, install CPython 3.13 and put FFmpeg and FFprobe on `PATH`. The desktop also checks `ffmpeg\bin` in the repository.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

[requirements.txt](../requirements.txt) installs the API and worker. Keep the speech server in its own environment. The API reads [configuration](../.env.example) from `.env`, with process environment variables taking precedence. Keep credentials, logs and job data out of Git.

## Standalone API

After setting up the [Python environment](#python-environment), run a single worker per database. Close any desktop instance using the same port or database first.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Check [API health](http://127.0.0.1:8000/api/v1/health) and see the [request and response reference](api.md). `DATA_DIR` defaults to `./data`. The supplied `.env.example` selects Cohere on port `8101`. Without a setting, the standalone API defaults to port `8100`.

## Windows desktop

Set up the [Python environment](#python-environment). Install Node.js LTS, stable Rust for MSVC, the Visual Studio C++ build tools and WebView2. Configure the [model services](#model-services) you need before launching.

```powershell
Set-Location desktop
npm.cmd ci
npm.cmd run tauri -- build --no-bundle -- --locked
Set-Location ..
Copy-Item -LiteralPath desktop\src-tauri\target\release\opticue-desktop.exe -Destination OptiCue.exe
.\OptiCue.exe
```

The copy command assumes Cargo's default target directory. Close the existing app and back up any root executable before replacing it. Keep `OptiCue.exe` beside the project files. `OptiCue.bat` is an optional developer shortcut. For distribution, [build the installer](../installer/README.md#build-from-source).

The [desktop launcher](../desktop/src-tauri/src/services.rs) reuses compatible services it finds on the expected ports. To override discovery, set these environment variables before launching the app.

| Component | Search order | Override |
| --- | --- | --- |
| Cohere | `.venv-cohere\Scripts`, then the legacy `cohere-transcribe-test` environment in the user profile | `OPTICUE_COHERE_PYTHON` points to the interpreter |
| Ollama | Bundled `ollama` directory, the per-user installation, then `PATH` | `OPTICUE_OLLAMA_EXE` points to the executable |
| FFmpeg and FFprobe | `ffmpeg\bin`, `PATH`, then `C:\ffmpeg\bin` | `OPTICUE_FFMPEG_BIN` points to the directory containing both tools |

## Model services

Text tracks bypass speech recognition. Extracting a text track or converting between Chinese scripts needs no AI models when research and AI double-check are off.

### Translation and review

For the default configuration, install and start Ollama on the host and run `ollama pull gemma4:12b`. To use another installed model, change `LLM_MODEL` in `.env` or choose it in the desktop under [Advanced settings → Models](user-guide.md#choose-a-language-model). The desktop can also import GGUF files from `models/llm`. It saves the choice in `data/models.json`, which takes priority over `LLM_MODEL` until you select the default model again. To remove an imported copy, run `ollama rm` with its `opticue/` name from `ollama list`.

For an OpenAI-compatible endpoint, set `LLM_PROVIDER=openai`, `OPENAI_BASE_URL`, `LLM_MODEL` and any required `OPENAI_API_KEY`. A remote provider receives the text supplied for inference. Background research can send title and name queries to Wikipedia and Wikidata.

### Cohere speech recognition

Use a separate Python 3.13 environment with [requirements-speech.txt](../requirements-speech.txt). These commands target a compatible NVIDIA GPU. For CPU inference, replace `cu128` with `cpu` in the wheel URL.

```powershell
py -3.13 -m venv .venv-cohere
.\.venv-cohere\Scripts\python.exe -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
.\.venv-cohere\Scripts\python.exe -m pip install -r requirements-speech.txt
.\.venv-cohere\Scripts\python.exe -m pip check
```

The Windows launcher starts Cohere on port `8101`. For Docker or the standalone API, start it in a separate terminal.

```powershell
.\.venv-cohere\Scripts\python.exe -m speech_server.cohere_server
```

The first transcription request loads the model. Use `COHERE_SPEECH_DEVICE` to override automatic device selection.

### Alternative speech service

The [Qwen server](../speech_server/server.py) uses a different Transformers version. Install it separately. This example uses CPU wheels.

```powershell
py -3.13 -m venv .venv-qwen
.\.venv-qwen\Scripts\python.exe -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv-qwen\Scripts\python.exe -m pip install qwen-asr==0.0.6 soundfile==0.14.0 fastapi==0.169.0 uvicorn==0.58.0 python-multipart==0.0.37
.\.venv-qwen\Scripts\python.exe -m speech_server.server
```

Set `SPEECH_URL=http://127.0.0.1:8100` for the standalone API or use the [Docker override](#docker-compose). The desktop starts its API with Cohere on `8101`.

## Developer checks

The [development requirements](../requirements-dev.txt) include the API packages and pytest. The Python suite uses temporary data and simulated model responses. One live Wikipedia check can skip when offline.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
Set-Location desktop
npm.cmd ci
npm.cmd test
npm.cmd run build
cargo.exe test --locked --manifest-path src-tauri/Cargo.toml --lib
Set-Location ..
```

With Docker running, validate the image and run the [smoke test](../tests/docker_smoke.py). It uploads synthetic audio to a temporary Compose project, verifies word timings and downloads both SRT and WebVTT using simulated providers.

```powershell
docker build --check .
.\.venv\Scripts\python.exe tests\docker_smoke.py
```

Before sharing logs or committing changes, check [data retention and privacy](maintenance.md#retention-and-privacy). Use `git check-ignore -v .env data/subtitle.db logs/api.log OptiCue.exe` to inspect the applicable ignore rules.
