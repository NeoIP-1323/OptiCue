"""Local speech server: Qwen3-ASR-1.7B with Qwen3-ForcedAligner-0.6B.

Runs on the PC, outside Docker. The API calls it over HTTP.
Device and model names are configurable, and CPU is supported (Intel Arc laptops, no NVIDIA).

    SPEECH_DEVICE=cpu            cpu, cuda:0, xpu (Intel GPU via PyTorch XPU, experimental)
    SPEECH_DTYPE=float32         float32 on CPU; bfloat16 or float16 on GPU
    SPEECH_MODEL=Qwen/Qwen3-ASR-1.7B
    SPEECH_ALIGNER=Qwen/Qwen3-ForcedAligner-0.6B
    SPEECH_PORT=8100

Start:  python -m speech_server.server
"""
from __future__ import annotations

import gc
import os
import tempfile
import threading
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile

DEVICE = os.environ.get("SPEECH_DEVICE", "cpu")
DTYPE = os.environ.get("SPEECH_DTYPE", "float32" if DEVICE == "cpu" else "bfloat16")
MODEL = os.environ.get("SPEECH_MODEL", "Qwen/Qwen3-ASR-1.7B")
ALIGNER = os.environ.get("SPEECH_ALIGNER", "Qwen/Qwen3-ForcedAligner-0.6B")
MAX_NEW_TOKENS = int(os.environ.get("SPEECH_MAX_NEW_TOKENS", "1024"))

app = FastAPI(title="Qwen3-ASR speech server")
_lock = threading.Lock()
_model = None


def _load():
    global _model
    if _model is not None:
        return _model
    import torch
    from qwen_asr import Qwen3ASRModel

    dtype = getattr(torch, DTYPE)
    _model = Qwen3ASRModel.from_pretrained(
        MODEL,
        dtype=dtype,
        device_map=DEVICE,
        max_inference_batch_size=1,
        max_new_tokens=MAX_NEW_TOKENS,
        forced_aligner=ALIGNER,
        forced_aligner_kwargs=dict(dtype=dtype, device_map=DEVICE),
    )
    return _model


def _unload():
    global _model
    _model = None
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        if hasattr(torch, "xpu") and torch.xpu.is_available():
            torch.xpu.empty_cache()
    except Exception:
        pass


@app.get("/health")
def health():
    return {"status": "ok", "loaded": _model is not None, "device": DEVICE, "dtype": DTYPE,
            "model": MODEL, "aligner": ALIGNER}


@app.post("/release")
def release():
    with _lock:
        _unload()
    return {"released": True}


@app.post("/transcribe")
async def transcribe(audio: UploadFile = File(...), language: str | None = Form(None)):
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty audio")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        with _lock:
            model = _load()
            results = model.transcribe(audio=path, language=language or None, return_time_stamps=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"speech model failed: {exc}") from exc
    finally:
        Path(path).unlink(missing_ok=True)
    r = results[0]
    words = []
    for ts in (getattr(r, "time_stamps", None) or []):
        items = ts if isinstance(ts, list) else getattr(ts, "items", None) or [ts]
        for it in items:
            text = getattr(it, "text", None)
            if text is None and isinstance(it, dict):
                text = it.get("text")
            start = getattr(it, "start_time", None)
            end = getattr(it, "end_time", None)
            if isinstance(it, dict):
                start = it.get("start_time", start)
                end = it.get("end_time", end)
            if text is None or start is None or end is None:
                continue
            words.append({"text": str(text), "start": float(start), "end": float(end)})
    return {"language": getattr(r, "language", None), "text": getattr(r, "text", ""), "words": words}


def main():
    import uvicorn
    uvicorn.run(app, host=os.environ.get("SPEECH_HOST", "0.0.0.0"), port=int(os.environ.get("SPEECH_PORT", "8100")))


if __name__ == "__main__":
    main()
