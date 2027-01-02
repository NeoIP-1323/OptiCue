# Subtitle API

[OptiCue](../README.md) · [Service setup](development.md) · [Subtitle quality](subtitle-quality.md)

Use `http://127.0.0.1:8000` for the Windows desktop service or standalone API and `http://127.0.0.1:8001` for Docker Compose. Open `/` for the web app, `/docs` for interactive requests or `/openapi.json` for the schema.

The usual request sequence is `POST /api/v1/jobs` → `GET /api/v1/jobs/{job_id}` → `GET /api/v1/jobs/{job_id}/subtitles`. Inspect the media first if you need to select a specific audio or subtitle stream.

## Extract a subtitle track

This example uploads a short video, selects its English text track and saves an SRT file. It runs without speech recognition, online research or a language model.

With the API running, use `python tools/demo_media.py` in the repository root to create the sample. This step needs FFmpeg on `PATH`. Run the Python example in the same directory with `httpx` installed. It writes `output/demo/OptiCue-demo.srt`. Change the port to `8001` for Compose.

```python
from pathlib import Path
from time import sleep

import httpx

sample = Path("output/demo/OptiCue-demo.mp4")
with httpx.Client(base_url="http://127.0.0.1:8000", timeout=30) as api:
    with sample.open("rb") as media:
        scan = api.post("/api/v1/subtitle-tracks", files={"file": media})
    info = scan.raise_for_status().json()
    track = next(t for t in info["tracks"] if t["supported"] and t["language"] == "en")
    request = api.post("/api/v1/jobs", data={
        "upload_token": info["upload_token"],
        "subtitle_stream": track["index"],
        "subtitle_fingerprint": info["fingerprint"],
        "research_enabled": "false",
        "review_mode": "off",
    })
    job_id = request.raise_for_status().json()["job_id"]
    for _ in range(60):
        job = api.get(f"/api/v1/jobs/{job_id}").raise_for_status().json()
        if job["status"] == "done":
            result = api.get(job["downloads"]["original_srt"]).raise_for_status()
            sample.with_suffix(".srt").write_bytes(result.content)
            break
        if job["status"] in ("failed", "cancelled"):
            raise RuntimeError(job["error"] or job["status"])
        sleep(1)
    else:
        raise TimeoutError(f"Check job {job_id} before resubmitting")
```

## Submit media

All paths below are relative to `/api/v1`. Send form fields for inspection and job creation. Use `multipart/form-data` for file uploads.

| Method | Path | Result |
| --- | --- | --- |
| POST | `/subtitle-tracks` | Inspect an uploaded `file` or a `local_path`. Returns `tracks`, `audio_tracks` and a shared `fingerprint` on a successful scan. An upload also returns a single-use `upload_token` valid for 15 minutes. |
| POST | `/jobs` | Queue a job with exactly one of `file`, `upload_token` or `local_path`. Returns HTTP `202` and a `job_id`. |

To transcribe the default audio, submit the media directly. To select a stream, use its absolute `index` from inspection. Send `audio_stream` with `audio_fingerprint` or `subtitle_stream` with `subtitle_fingerprint`. Choose one pair and copy the scan's `fingerprint` into the matching field. A supported text track bypasses audio processing.

Uploads default to a 2,048 MiB limit (`MAX_UPLOAD_MB`). A local path must be readable by the API process and the request must come from the same machine over a loopback connection. Use uploads with Docker. If a token expires or has already been consumed, scan the file again after HTTP `410`.

| Job field | API default | Effect |
| --- | --- | --- |
| `title` | Inferred from filename | Supplies context for research. |
| `spoken_language` | `auto` | Hints at the spoken language. A recognized subtitle track language takes precedence. |
| `target_language` | `none` | Set a language code such as `zh-Hant` to request translation. |
| `audio_preprocessing` | `true` | Enables additional audio checks for speech input. |
| `research_enabled` | `true` | Allows title and terminology research. |
| `review_mode` | `full` | Review every line, use `focused` for flagged lines or `off` to skip AI review. The desktop defaults to `focused`. |
| `release_models` | `false` | Requests local cleanup of an app-managed Ollama model after use. |

## Track and recover jobs

| Method | Path | Result |
| --- | --- | --- |
| GET | `/jobs` | The 50 most recent jobs, newest first. |
| GET | `/jobs/{job_id}` | Status, planned stages, progress, language decisions, quality checks and download paths. |
| POST | `/jobs/{job_id}/cancel` | Stop a queued or running job. Repeating a cancellation returns the cancelled job. |
| POST | `/jobs/{job_id}/retry` | Verify the original media and queue a failed or cancelled job with its saved options and compatible checkpoints. Returns `202`. |
| POST | `/jobs/{job_id}/reconnect` | Local jobs only. Send the saved `local_path` as a form field. Check `media_ok` separately from the job status. |

For jobs created with `local_path`, these three POST operations require loopback. Submit a new job to change a track or language. A conflicting retry or cancellation returns `409`.

## Read results

| Method | Path | Result |
| --- | --- | --- |
| GET | `/jobs/{job_id}/background` | Saved research or the reason it was skipped. Returns `404` until available. |
| GET | `/jobs/{job_id}/corrections` | Accepted changes, source flags and translation flags. |
| GET | `/jobs/{job_id}/cues` | Timed lines. Add `?include_words=true` for measured word timings where available. |
| GET | `/jobs/{job_id}/subtitles` | Set `format=srt` or `vtt` and `version=original`, `translated` or `bilingual`. Defaults to the source SRT. |

Wait for `status=done` and `percent=100` before downloading. Early requests return `409`. Both `original` and its alias `corrected` export the corrected source. A missing translation returns `404`. Desktop edits and styled ASS exports stay in the editor.

## Request editing suggestions

These routes accept JSON from loopback and return proposed edits. The caller decides which changes to apply. The two job routes require completed subtitles.

| Method | Path | Request |
| --- | --- | --- |
| POST | `/jobs/{job_id}/suggestion` | Send `cue_id`, `version`, `text` and `source_text` for one line. Each text field allows up to 512 characters. |
| POST | `/jobs/{job_id}/assistant` | Send the current draft and an instruction for `original` or `translated`. The assistant can use saved job context. |
| POST | `/editor/assistant` | Use the same request for an imported track with `version=original`. No generation job is required. |

```json
{
  "version": "original",
  "instruction": "Use the station name North Quay.",
  "lines": [
    {"id": 1, "text": "Next stop, North Key.", "source": "Next stop, North Key.", "editable": true}
  ]
}
```

Send 1–8 editable lines and up to 12 lines total. Use unique positive integer IDs and set `editable` to `false` for context. The instruction allows 1,200 characters and each `text` or `source` allows 768. Check `changes` even when the response includes `skipped_ids`, `retry_count` or `interrupted`. A busy model returns `409`.

## Check service status

| Method | Path | Result |
| --- | --- | --- |
| GET | `/health` | API capabilities, model configuration and FFmpeg availability. A successful response alone does not establish model readiness. |
| GET | `/languages` | Language codes and speech hints. A null `speech_hints` value means support is unknown. |
| GET | `/monitor` | Quality signal, target, control action and log. The `limit` parameter accepts 1–500 and defaults to 50. |

## Choose a language model

These routes accept loopback requests only. Model selection requires the Ollama provider. With an OpenAI-compatible endpoint, set `LLM_MODEL` in `.env`.

| Method | Path | Result |
| --- | --- | --- |
| GET | `/models` | The `current` model ID, available `models`, import progress in `task` and the read-only `speech` model. |
| POST | `/models/select` | Send JSON with the `id` of a listed model. Installed models switch immediately. A new GGUF file is imported in the background. |

Poll `/models` until `task.state` is `done` or `failed`. The previous model stays active if an import fails. Selection returns `409` while a job is queued or running, during another import or when a file cannot be used. See the [supported files](user-guide.md#choose-a-language-model).

## Speech service

The [Cohere speech service](../speech_server/cohere_server.py) runs separately on port `8101` in the desktop setup. It exposes `GET /health`, `POST /transcribe` with multipart `audio` and optional `language`, and `POST /release` to unload the model.
