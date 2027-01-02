"""FastAPI application: upload, job progress, support document, corrections, downloads, monitor, health."""
from __future__ import annotations

import asyncio
import json
import secrets
import math
import re
import shutil
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .embedded import EmbeddedError, probe_subtitles, selected_audio_track, selected_track

from .titles import normalize_title, title_from_filename
from .checkpoints import source_signature, verify_source
from .config import Settings, load_settings
from .db import Database, now
from .editor_assistant import AssistantRequest, assist_subtitles
from .export import to_bilingual_srt, to_bilingual_vtt, to_srt, to_vtt
from .languages import LANGUAGES, chinese_conversion, normalize_requested_spoken, normalize_target, same_language
from .llm import LLMError, OllamaClient, OpenAICompatibleClient
from .lookup import WikipediaLookup
from .model_library import ModelError, ModelLibrary
from .pipeline import Pipeline, Worker
from . import cancellation
from .progress import STAGE_LABELS, plan_stages
from .speech import HttpSpeechClient, speech_hints
from .suggestions import SuggestionRequest, suggest_cue

STATIC = Path(__file__).parent / "static"
ALLOWED_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts",
               ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}


def build_components(settings: Settings):
    if settings.speech_backend == "fake":
        from .fakes import FakeSpeech
        speech = FakeSpeech()
    else:
        speech = HttpSpeechClient(settings.speech_url, settings.speech_timeout, settings.speech_chunk_seconds, settings.speech_language)
    if settings.llm_provider == "fake":
        from .fakes import FakeLLM
        llm = FakeLLM()
    elif settings.llm_provider == "openai":
        llm = OpenAICompatibleClient(settings.openai_base_url, settings.llm_model, settings.openai_api_key,
                                     settings.llm_timeout, settings.llm_temperature)
    else:
        llm = OllamaClient(settings.ollama_url, settings.llm_model, settings.llm_timeout, settings.llm_temperature)
    if settings.lookup_backend == "fake":
        from .fakes import FakeLookup
        lookup = FakeLookup()
    else:
        lookup = WikipediaLookup(settings.lookup_timeout, settings.lookup_user_agent)
    return speech, llm, lookup



class ModelChoice(BaseModel):
    id: str = Field(min_length=1, max_length=1024)


def _check_translation_model(settings: Settings, model: str) -> None:
    """Check the configured provider without loading a model or sending dialogue."""
    if settings.llm_provider == "fake":
        return
    if not model:
        raise HTTPException(503, "Set LLM_MODEL in .env and restart the subtitle service, or choose No translation.")
    compatible = settings.llm_provider == "openai"
    url = settings.openai_base_url + "/models" if compatible else settings.ollama_url + "/api/tags"
    headers = {}
    if compatible and settings.openai_api_key:
        headers["Authorization"] = f"Bearer {settings.openai_api_key}"
    try:
        response = httpx.get(url, headers=headers, timeout=3.0)
        # Some compatible servers implement chat completions without a model catalogue.
        if compatible and response.status_code in {404, 405, 501}:
            return
        if response.status_code in {401, 403}:
            raise HTTPException(503, "The model server denied access. Check its credentials and permissions.")
        response.raise_for_status()
        data = response.json()
        models = data.get("data" if compatible else "models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            raise ValueError("Missing model list")
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        raise HTTPException(503, "Couldn’t check the language model. Check the server and retry, or choose No translation.") from exc
    for item in models:
        if not isinstance(item, dict):
            continue
        if compatible:
            if item.get("id") == model:
                return
        elif any(isinstance(name, str) and name.removesuffix(":latest") == model.removesuffix(":latest")
                 for name in (item.get("model"), item.get("name"))):
            return
    raise HTTPException(503, f"The language model {model} is missing. Choose another in Advanced settings, or check LLM_MODEL and restart the subtitle service.")


def _client_is_localhost(request: Request) -> bool:
    """True when the caller is on this machine. local_path is refused from anywhere else."""
    host = (request.client.host if request.client else "") or ""
    return host in {"127.0.0.1", "::1", "localhost"}


def _local_media(request: Request, value: str) -> Path:
    if not _client_is_localhost(request):
        raise HTTPException(status_code=403, detail="local_path is only allowed from localhost")
    try:
        src = Path(value).expanduser().resolve(strict=True)
        if not src.is_file():
            raise HTTPException(status_code=422, detail="local_path is not a file")
        if src.suffix.lower() not in ALLOWED_EXT:
            raise HTTPException(status_code=415, detail=f"unsupported file type {src.suffix.lower() or '(none)'}")
        if not src.stat().st_size:
            raise HTTPException(status_code=422, detail="empty file")
        return src
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(status_code=422, detail="local_path does not exist")


def _discard_upload(media: Path):
    # Only called for server-created files before they have been queued.
    media.unlink(missing_ok=True)
    try:
        media.parent.rmdir()
    except OSError:
        pass


def _store_upload(file: UploadFile, folder: Path, max_mb: int) -> tuple[Path, str]:
    filename = Path(file.filename or "upload").name
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=415, detail=f"unsupported file type {ext or '(none)'}")
    folder.mkdir(parents=True, exist_ok=False)
    media = folder / ("upload" + ext)
    size = 0
    try:
        with media.open("xb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > max_mb * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="file too large")
                out.write(chunk)
        if not size:
            raise HTTPException(status_code=422, detail="empty file")
        return media, filename
    except Exception:
        _discard_upload(media)
        raise


def _attach_word_times(data_dir: Path, job_id: str, cues: list[dict[str, Any]]) -> None:
    """Enrich the response only. Older jobs and partially written files remain editable."""
    if not cues or not re.fullmatch(r"job_[A-Za-z0-9_-]+", job_id):
        return
    try:
        path = data_dir.resolve(strict=True) / "jobs" / job_id / "word_times.json"
        # Reject redirected job directories or timing files, including Windows junctions.
        if path.resolve(strict=True) != path or not path.is_file():
            return
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RuntimeError):
        return
    if not isinstance(doc, dict) or doc.get("job_id", job_id) != job_id or not isinstance(doc.get("words"), list):
        return

    by_id = {cue["id"]: cue for cue in cues}
    for word in doc["words"]:
        if not isinstance(word, dict) or type(word.get("cue_id")) is not int:
            continue
        cue = by_id.get(word["cue_id"])
        text = word.get("text")
        if cue is None or not isinstance(text, str) or not text.strip() or re.search(r"[\ud800-\udfff]", text):
            continue
        start, end = word.get("start"), word.get("end")
        if type(start) not in (int, float) or type(end) not in (int, float):
            continue
        try:
            start, end = float(start), float(end)
        except OverflowError:
            continue
        if not (0 <= start < end and math.isfinite(end)):
            continue
        # Never offer an estimated/restored token as a measured editor cut.
        if (word.get("timing", "measured") != "measured" or word.get("ambiguous")
                or start < cue["start"] - .001 or end > cue["end"] + .001
                or end <= cue["start"] or start >= cue["end"]):
            continue
        cue.setdefault("words", []).append({"text": text, "start": start, "end": end})
    for cue in cues:
        if "words" in cue:
            cue["words"].sort(key=lambda word: word["start"])


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    # Apply the saved model before any client or interrupted job reads the settings.
    library = ModelLibrary(settings)
    db = Database(settings.db_path)
    speech, llm, lookup = build_components(settings)
    pipeline = Pipeline(settings, db, speech, llm, lookup)
    worker = Worker(pipeline, db)
    # The browser can inspect and confirm a single upload. Desktop selections
    # always keep using the original local path. Never accept a path from a token.
    pending: dict[str, tuple[Path, str, asyncio.TimerHandle]] = {}

    def expire_upload(token: str):
        record = pending.pop(token, None)
        if record:
            media, _, timer = record
            timer.cancel()
            _discard_upload(media)

    # A single API process owns the queue. Serialize the editor's short batches
    # with the entire job, including speech inference and model cleanup.
    model_lock = threading.Lock()

    def use_model(name: str | None = None) -> None:
        # Every inference caller holds model_lock, so a new choice never reaches
        # a running job. Jobs keep the model they were created with.
        if isinstance(llm, (OllamaClient, OpenAICompatibleClient)):
            llm.model = name or settings.llm_model

    @contextmanager
    def generation_context(job):
        while not model_lock.acquire(timeout=0.1):
            cancellation.check()
        try:
            cancellation.check()
            use_model(job.get("llm_model"))
            before = getattr(llm, "request_count", 0)
            try:
                yield
            finally:
                if (job.get("release_models") and isinstance(llm, OllamaClient)
                        and llm.request_count > before):
                    llm.release_owned_model()
        finally:
            model_lock.release()

    @contextmanager
    def editor_context():
        if not model_lock.acquire(blocking=False):
            raise HTTPException(409, "Local AI is busy. Wait for the current task to finish, then try again.")
        try:
            use_model()
            yield
        finally:
            model_lock.release()

    pipeline.generation_context = generation_context

    app = FastAPI(title="OptiCue", version="1.0.0")
    app.state.settings = settings
    app.state.db = db
    app.state.pipeline = pipeline
    app.state.worker = worker
    app.state.library = library

    @app.on_event("startup")
    def _startup() -> None:
        if settings.start_worker:
            worker.start()

    @app.on_event("shutdown")
    def _shutdown() -> None:
        worker.stop()
        for token in list(pending):
            expire_upload(token)

    def _job_or_404(job_id: str) -> dict[str, Any]:
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="job not found")
        return job

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "generation_options": True,
            "job_recovery": True,
            "job_cancellation": True,
            "audio_preprocessing": True,
            "embedded_subtitles": True,
            "audio_tracks": True,
            "speech_backend": settings.speech_backend,
            "llm_provider": settings.llm_provider,
            "llm_model_configured": bool(settings.llm_model) or settings.llm_provider == "fake",
            "llm_model": settings.llm_model or None,
            "local_ollama": isinstance(llm, OllamaClient) and settings.ollama_url in {
                "http://127.0.0.1:11434", "http://localhost:11434",
            },
            "ffmpeg_ready": shutil.which("ffmpeg") is not None,
            "ffprobe_ready": shutil.which("ffprobe") is not None,
        }

    def _require_local_models(request: Request) -> None:
        if not _client_is_localhost(request):
            raise HTTPException(403, "Models can only be managed from the local desktop.")

    def _models_view() -> dict[str, Any]:
        info = speech.health(timeout=0.75) if isinstance(speech, HttpSpeechClient) else {}
        return {**library.describe(), "speech": {
            "model": info.get("model"), "loaded": info.get("loaded"), "reachable": bool(info.get("reachable")),
        }}

    @app.get("/api/v1/models")
    def list_models(request: Request) -> dict[str, Any]:
        _require_local_models(request)
        return _models_view()

    @app.post("/api/v1/models/select")
    def select_model(choice: ModelChoice, request: Request) -> dict[str, Any]:
        """Switch to an installed model, or import a GGUF file in the background."""
        _require_local_models(request)
        if db.queued_jobs() or db.unfinished_running():
            raise HTTPException(409, "Wait for the current job to finish before changing the model.")
        try:
            library.select(choice.id)
        except ModelError as exc:
            raise HTTPException(409, str(exc)) from exc
        return _models_view()

    @app.get("/api/v1/languages")
    def languages() -> dict[str, Any]:
        # Service capabilities describe speech input only. Never hide output languages.
        hints = speech_hints(speech.health(timeout=0.75)) if isinstance(speech, HttpSpeechClient) else None
        return {"speech_hints": hints, "languages": [{"code": "none", "name": "No translation"}] + [
            {"code": c, "name": n} for c, n in LANGUAGES.items()]}

    @app.post("/api/v1/subtitle-tracks")
    async def subtitle_tracks(request: Request, local_path: str | None = Form(None),
                              file: UploadFile | None = File(None)):
        """Inspect without starting generation. Browser uploads expire unless confirmed."""
        if local_path and file is None:
            try:
                return await run_in_threadpool(probe_subtitles, _local_media(request, local_path))
            except EmbeddedError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not file or local_path:
            raise HTTPException(status_code=422, detail="Choose one media file.")
        folder = settings.data_dir / "jobs" / ("job_" + uuid.uuid4().hex[:10])
        media, filename = await run_in_threadpool(_store_upload, file, folder, settings.max_upload_mb)
        token = secrets.token_urlsafe(32)
        timer = asyncio.get_running_loop().call_later(15 * 60, expire_upload, token)
        pending[token] = media, filename, timer
        try:
            info = await run_in_threadpool(probe_subtitles, media)
        except EmbeddedError as exc:
            info = {"tracks": [], "warning": str(exc)}
        return {**info, "upload_token": token}

    @app.post("/api/v1/jobs", status_code=202)
    async def create_job(
        request: Request,
        file: UploadFile | None = File(None),
        local_path: str | None = Form(None),
        title: str | None = Form(None),
        target_language: str | None = Form("none"),
        spoken_language: str | None = Form("auto"),
        audio_preprocessing: bool = Form(True),
        research_enabled: bool = Form(True),
        review_mode: Literal["off", "focused", "full"] = Form("full"),
        release_models: bool = Form(False),
        upload_token: str | None = Form(None, max_length=100),
        subtitle_stream: int | None = Form(None, ge=0),
        subtitle_fingerprint: str | None = Form(None, max_length=128),
        audio_stream: int | None = Form(None, ge=0),
        audio_fingerprint: str | None = Form(None, max_length=128),
    ) -> dict[str, Any]:
        """Create a job from an uploaded file, or from a local_path on localhost.

        For the PC desktop app, local_path keeps the video on disk. The pipeline
        reads either a confirmed text track or the audio for recognition.
        The whole multi-GB video is never loaded into RAM or copied into
        the job directory. File upload remains for small / non-local use.
        """
        target = normalize_target(target_language)
        if target is None:
            raise HTTPException(status_code=422, detail="unsupported target_language; use a supported code or 'none'")
        requested_spoken = normalize_requested_spoken(spoken_language)
        if requested_spoken == "":
            raise HTTPException(status_code=422, detail="unsupported spoken_language; use a supported code or 'auto'")

        local = (local_path or "").strip() or None
        media: Path
        filename: str

        if subtitle_fingerprint is not None and subtitle_stream is None:
            raise HTTPException(status_code=422, detail="Select a subtitle track for this file.")
        if audio_fingerprint is not None and audio_stream is None:
            raise HTTPException(status_code=422, detail="Select an audio track for this file.")
        if subtitle_stream is not None and audio_stream is not None:
            raise HTTPException(status_code=422, detail="Choose a subtitle track or an audio track, not both.")
        if sum(bool(field) for field in (local, file, upload_token)) != 1:
            raise HTTPException(status_code=422, detail="Provide one file upload, upload token or local_path")
        if upload_token:
            record = pending.pop(upload_token, None)
            if not record:
                raise HTTPException(status_code=410, detail="Upload expired. Please choose the file again.")
            media, filename, timer = record
            timer.cancel()
            job_dir = media.parent
        else:
            job_dir = settings.data_dir / "jobs" / ("job_" + uuid.uuid4().hex[:10])
            if local:
                media = _local_media(request, local)
                filename = media.name
            else:
                media, filename = await run_in_threadpool(_store_upload, file, job_dir, settings.max_upload_mb)
        job_id = job_dir.name

        try:
            signature = source_signature(media)
        except (ValueError, OSError, RuntimeError) as exc:
            if not local:
                _discard_upload(media)
            raise HTTPException(422, "The selected file is unavailable. Choose it again.") from exc

        audio_position = None
        if subtitle_stream is not None or audio_stream is not None:
            try:
                info = await run_in_threadpool(probe_subtitles, media)
                if audio_stream is not None:
                    track = selected_audio_track(info, audio_stream, audio_fingerprint)
                    audio_fingerprint = info["fingerprint"]
                    audio_position = info["audio_tracks"].index(track)
                else:
                    track = selected_track(info, subtitle_stream, subtitle_fingerprint)
                    requested_spoken = track["language"] or requested_spoken
                    subtitle_fingerprint = info["fingerprint"]
            except EmbeddedError as exc:
                if not local:
                    _discard_upload(media)
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        clean_title = (title or "").strip() or title_from_filename(filename)
        if clean_title:
            clean_title = normalize_title(clean_title) or clean_title
        audio_preprocessing = audio_preprocessing and subtitle_stream is None
        stages = plan_stages(
            bool(clean_title), target != "none" and not same_language(target, requested_spoken),
            research_enabled, review_mode, embedded=subtitle_stream is not None,
            convert_script=chinese_conversion(target, requested_spoken),
            audio_preprocessing=audio_preprocessing,
        )
        # One snapshot for the check and the saved job. A model import can finish in between.
        llm_model = settings.llm_model
        if "translating" in stages:
            try:
                await run_in_threadpool(_check_translation_model, settings, llm_model)
            except HTTPException:
                if not local:
                    _discard_upload(media)
                raise
        if local:
            job_dir.mkdir(parents=True, exist_ok=False)
            (job_dir / "source_path.txt").write_text(str(media), encoding="utf-8")
        stamp = now()
        db.create_job({
            "job_id": job_id,
            "status": "queued",
            "stage": "uploaded",
            "percent": 0.0,
            "title": clean_title,
            "target_language": target,
            "requested_spoken_language": requested_spoken,
            "subtitle_stream": subtitle_stream,
            "subtitle_fingerprint": subtitle_fingerprint,
            "audio_stream": audio_stream,
            "audio_position": audio_position,
            "audio_track_count": len(info["audio_tracks"]) if audio_stream is not None else None,
            "audio_fingerprint": audio_fingerprint,
            "original_filename": filename,
            "source_signature": signature,
            "media_is_local": int(local is not None),
            "attempt_at": stamp,
            "media_path": str(media),
            "audio_preprocessing": int(audio_preprocessing),
            "research_enabled": int(research_enabled),
            "review_mode": review_mode,
            "release_models": int(release_models and _client_is_localhost(request)),
            "llm_model": llm_model or None,
            "planned_stages": json.dumps(stages),
            "created_at": stamp,
            "updated_at": stamp,
        })
        if settings.start_worker:
            worker.submit(job_id)
        return {"job_id": job_id, "status": "queued", "stage": "uploaded", "percent": 0.0,
                "title": clean_title, "target_language": target, "audio_preprocessing": audio_preprocessing}

    @app.get("/api/v1/jobs")
    def list_jobs() -> dict[str, Any]:
        return {"jobs": [_job_view(j) for j in db.list_jobs()]}

    def _job_view(job: dict[str, Any]) -> dict[str, Any]:
        stages = json.loads(job["planned_stages"] or "[]")
        quality = json.loads(job["quality"]) if job.get("quality") else None
        done = job["status"] == "done"
        return {
            "job_id": job["job_id"],
            "status": job["status"],
            "stage": job["stage"],
            "stage_label": STAGE_LABELS.get(job["stage"], job["stage"]),
            "percent": job["percent"],
            "failed_stage": job.get("failed_stage"),
            "original_filename": (job.get("original_filename") or "").replace("\\", "/").rsplit("/", 1)[-1],
            "can_retry": job["status"] in ("failed", "cancelled") and bool(job.get("source_signature")),
            "attempt_at": job.get("attempt_at") or job["created_at"],
            "error": job.get("error"),
            "title": job.get("title"),
            "target_language": job["target_language"],
            "spoken_language": job.get("spoken_language"),
            "speech_info": json.loads(job["speech_info"]) if job.get("speech_info") else {},
            "subtitle_stream": job.get("subtitle_stream"),
            "audio_stream": job.get("audio_stream"),
            "audio_position": job.get("audio_position"),
            "audio_track_count": job.get("audio_track_count"),
            "audio_fingerprint": job.get("audio_fingerprint"),
            "work_progress": json.loads(job["work_progress"]) if job.get("work_progress") else None,
            "language_model": job.get("llm_model") or settings.llm_model or settings.llm_provider,
            "requested_spoken_language": job.get("requested_spoken_language") or "auto",
            "planned_stages": stages,
            "audio_preprocessing": bool(job["audio_preprocessing"]),
            "research_enabled": bool(job.get("research_enabled", True)),
            "review_mode": job.get("review_mode", "full"),
            "stage_detail": job.get("stage_detail"),
            "research_summary": job.get("research_summary"),
            "research_ran": bool(job.get("research_ran")),
            "research_status": job.get("research_status"),
            "translation_made": bool(job.get("translation_made")),
            "translation_skip_reason": job.get("translation_skip_reason"),
            "needs_review": bool(job.get("needs_review")),
            "quality": quality,
            "downloads": {
                "original_srt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt" if done else None,
                "original_vtt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=vtt" if done else None,
                "translated_srt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt&version=translated" if done and job.get("translation_made") else None,
                "translated_vtt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=vtt&version=translated" if done and job.get("translation_made") else None,
                "bilingual_srt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=srt&version=bilingual" if done and job.get("translation_made") else None,
                "bilingual_vtt": f"/api/v1/jobs/{job['job_id']}/subtitles?format=vtt&version=bilingual" if done and job.get("translation_made") else None,
            },
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
        }

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        return _job_view(_job_or_404(job_id))

    @app.post("/api/v1/jobs/{job_id}/reconnect")
    def reconnect(request: Request, job_id: str, local_path: str = Form(...)) -> dict[str, Any]:
        """Validate the desktop's stored path without returning private paths over HTTP."""
        if not _client_is_localhost(request):
            raise HTTPException(403, "Only the local desktop can reconnect a file.")
        job = _job_or_404(job_id)
        if not job.get("media_is_local"):
            raise HTTPException(409, "This is not a desktop job.")
        result = {"job": _job_view(job), "media_ok": False}
        try:
            verify_source(job, Path(local_path))
        except ValueError as exc:
            # A missing video must not lock the user out of finished exports.
            return {**result, "problem": str(exc)}
        return {**result, "media_ok": True}

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
        job = _job_or_404(job_id)
        if job.get("media_is_local") and not _client_is_localhost(request):
            raise HTTPException(403, "Only the local desktop can stop this job.")
        result = pipeline.cancel(job_id, job["attempt_at"])
        if result is None:
            raise HTTPException(404, "job not found")
        if result["status"] != "cancelled":
            raise HTTPException(409, "Only queued or running jobs can be stopped.")
        return _job_view(result)

    @app.post("/api/v1/jobs/{job_id}/retry", status_code=202)
    def retry_job(request: Request, job_id: str) -> dict[str, Any]:
        """Resume the saved attempt. Never accept replacement media or options here."""
        job = _job_or_404(job_id)
        if job.get("media_is_local") and not _client_is_localhost(request):
            raise HTTPException(403, "Only the local desktop can retry this job.")
        if job["status"] not in ("failed", "cancelled"):
            raise HTTPException(409, "Only stopped or failed jobs can be resumed.")
        if not job.get("source_signature"):
            raise HTTPException(409, "This old job cannot be verified. Choose the file again.")
        media = Path(job["media_path"])
        try:
            verify_source(job, media)
            if job.get("subtitle_stream") is not None:
                selected_track(probe_subtitles(media), job["subtitle_stream"], job["subtitle_fingerprint"])
            elif job.get("audio_stream") is not None:
                selected_audio_track(probe_subtitles(media), job["audio_stream"], job["audio_fingerprint"])
        except (ValueError, EmbeddedError) as exc:
            raise HTTPException(409, str(exc)) from exc
        if "translating" in json.loads(job["planned_stages"] or "[]"):
            _check_translation_model(settings, job.get("llm_model") or settings.llm_model)
        try:
            queued = pipeline.retry(job)
        except TimeoutError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not queued:
            raise HTTPException(409, "This job has already been retried.")
        if settings.start_worker:
            worker.submit(job_id)
        return _job_view(queued)

    @app.get("/api/v1/jobs/{job_id}/background")
    def get_background(job_id: str) -> Any:
        _job_or_404(job_id)
        doc = db.get_background(job_id)
        if doc is None:
            return JSONResponse(status_code=404, content={"detail": "support document not ready"})
        return doc

    @app.get("/api/v1/jobs/{job_id}/corrections")
    def get_corrections(job_id: str) -> dict[str, Any]:
        _job_or_404(job_id)
        rows = db.get_corrections(job_id)
        return {
            "job_id": job_id,
            "grammar_changes": [r for r in rows if r["kind"] == "grammar_change"],
            "grammar_flags": [r for r in rows if r["kind"] == "grammar_flag"],
            "translation_flags": [r for r in rows if r["kind"] == "translation_flag"],
        }

    @app.get("/api/v1/jobs/{job_id}/cues")
    def get_cues(job_id: str, include_words: bool = False) -> dict[str, Any]:
        _job_or_404(job_id)
        cues = db.get_cues(job_id)
        if include_words:
            _attach_word_times(settings.data_dir, job_id, cues)
        return {"job_id": job_id, "cues": cues}

    def _editor_job(job_id: str, version: str, request: Request):
        if not _client_is_localhost(request):
            raise HTTPException(403, "subtitle suggestions are only available from localhost")
        job = _job_or_404(job_id)
        if job["status"] != "done" or job["percent"] < 100:
            raise HTTPException(409, "wait for subtitle generation to finish")
        if version == "translated" and not job["translation_made"]:
            raise HTTPException(404, "no translated subtitle for this job")
        return job

    def _assist(item: AssistantRequest, job: dict, background: dict):
        try:
            with editor_context():
                return assist_subtitles(llm, item, job, background)
        except LLMError as exc:
            raise HTTPException(503, "Language model unavailable. Check local services.") from exc
        except ValueError as exc:
            raise HTTPException(502, "Couldn't validate the proposed edits. Your draft is unchanged.") from exc

    @app.post("/api/v1/jobs/{job_id}/assistant")
    def edit_draft(job_id: str, item: AssistantRequest, request: Request):
        job = _editor_job(job_id, item.version, request)
        return _assist(item, job, db.get_background(job_id) or {})

    @app.post("/api/v1/editor/assistant")
    def edit_import(item: AssistantRequest, request: Request):
        # External subtitles live in the editor. A model request receives only
        # the selected draft lines and context, never a path or a synthetic job.
        if not _client_is_localhost(request):
            raise HTTPException(403, "subtitle suggestions are only available from localhost")
        if item.version != "original":
            raise HTTPException(422, "Imported subtitles have one editable track.")
        return _assist(item, {}, {})

    @app.post("/api/v1/jobs/{job_id}/suggestion")
    def suggest_subtitle(job_id: str, item: SuggestionRequest, request: Request) -> dict[str, str]:
        job = _editor_job(job_id, item.version, request)
        if not item.text.strip() or not item.source_text.strip():
            raise HTTPException(422, "subtitle and source text cannot be blank")
        cues = db.get_cues(job_id)
        index = next((i for i, cue in enumerate(cues) if cue["id"] == item.cue_id), None)
        if index is None:
            raise HTTPException(404, "subtitle cue not found")
        try:
            with editor_context():
                return suggest_cue(llm, item, job, db.get_background(job_id) or {}, cues, index)
        except LLMError as exc:
            raise HTTPException(503, "language model unavailable, check local services") from exc
        except ValueError as exc:
            raise HTTPException(502, "language model returned an invalid suggestion") from exc

    @app.get("/api/v1/jobs/{job_id}/subtitles")
    def get_subtitles(
        job_id: str,
        format: str = Query("srt"),
        version: str = Query("original"),
    ) -> Response:
        job = _job_or_404(job_id)
        fmt = format.lower()
        if fmt not in {"srt", "vtt"}:
            raise HTTPException(status_code=422, detail="format must be srt or vtt")
        if version not in {"original", "corrected", "translated", "bilingual"}:
            raise HTTPException(status_code=422, detail="version must be original, translated or bilingual")
        if job["status"] != "done" or float(job["percent"]) < 100.0:
            raise HTTPException(status_code=409, detail="subtitles are available when the job is at 100%")
        if version in {"translated", "bilingual"} and not job.get("translation_made"):
            raise HTTPException(status_code=404, detail="no translated subtitle for this job")
        cues = db.get_cues(job_id)
        if version == "bilingual":
            body = to_bilingual_srt(cues) if fmt == "srt" else to_bilingual_vtt(cues)
            suffix = "bilingual"
        else:
            key = "translated_text" if version == "translated" else "corrected_text"
            body = to_srt(cues, key) if fmt == "srt" else to_vtt(cues, key)
            suffix = "translated" if version == "translated" else "corrected"
        name = f"{job_id}_{suffix}.{fmt}"
        media = "application/x-subrip" if fmt == "srt" else "text/vtt"
        return Response(content=body, media_type=f"{media}; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/v1/monitor")
    def monitor(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
        logs = db.get_monitor(limit)
        done = [l for l in logs if "signal" in l]
        latest = done[0] if done else None
        return {
            "signal": latest["signal"] if latest else None,
            "target": settings.monitor_target,
            "control_action": latest.get("control_action") if latest else None,
            "log": logs,
        }

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
