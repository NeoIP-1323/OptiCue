"""Local speech server for Cohere Transcribe 2.0.

Same HTTP contract as speech_server/server.py (Qwen3-ASR), so the API can call it unchanged:
    GET  /health
    POST /release
    POST /transcribe   multipart: audio=<wav>, optional language=<name or code>
Returns {"language": str|None, "text": str, "words": [{"text","start","end"}]}.
Word times are Cohere Transcribe 2.0's own word timestamps (align_word_timestamps).

Run with the Cohere environment:
    .venv-cohere/Scripts/python.exe -m speech_server.cohere_server
COHERE_SPEECH_DEVICE defaults to auto. Set it to cpu or a CUDA device to override.
"""
from __future__ import annotations

import asyncio
import difflib
import gc
import os
import tempfile
import threading
from contextlib import suppress
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

MODEL = os.environ.get("COHERE_SPEECH_MODEL", "CohereLabs/cohere-transcribe-2.0")
ALIGNER = "Cohere Transcribe 2.0 word timestamps"
DEVICE = os.environ.get("COHERE_SPEECH_DEVICE", "").strip().lower() or "auto"
PORT = int(os.environ.get("COHERE_SPEECH_PORT", "8101"))

# Names the API sends when a spoken language is chosen (Qwen3-ASR names), mapped to Cohere language codes.
_LANGUAGE_CODES = {
    "english": "en", "chinese": "zh", "japanese": "ja", "korean": "ko", "french": "fr",
    "german": "de", "spanish": "es", "italian": "it", "portuguese": "pt", "arabic": "ar",
    "vietnamese": "vi", "dutch": "nl", "polish": "pl", "greek": "el",
}
_CODE_NAMES = {
    "en": "English", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "fr": "French",
    "de": "German", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ar": "Arabic",
    "vi": "Vietnamese", "nl": "Dutch", "pl": "Polish", "el": "Greek",
}
_PUNCT = set("\u3002\u3001\uff0c,.\uff01\uff1f!?\u2026\uff1a:\uff1b;")

app = FastAPI(title="Cohere Transcribe 2.0 speech server")
_lock = threading.Lock()
_processor = None
_model = None


def _language_code(language: str | None) -> str | None:
    if not language or not language.strip():
        return None
    v = language.strip().lower()
    if v in _LANGUAGE_CODES:
        return _LANGUAGE_CODES[v]
    if v in _CODE_NAMES:
        return v
    return None


def _inference_target(torch):
    """Resolve the device only when speech is requested, including on CPU-only builds."""
    device = torch.device("cuda" if DEVICE == "auto" else DEVICE)
    if device.type != "cuda":
        return device, torch.float32
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("No usable CUDA device.")
        with torch.cuda.device(device):
            native_bf16 = torch.cuda.is_bf16_supported(including_emulation=False)
    except (RuntimeError, AssertionError) as exc:
        # The driver may list a device whose capabilities cannot be queried.
        if DEVICE == "auto":
            return torch.device("cpu"), torch.float32
        raise RuntimeError("CUDA is unavailable. Set COHERE_SPEECH_DEVICE to auto or cpu.") from exc
    return device, torch.bfloat16 if native_bf16 else torch.float16


def _load():
    global _processor, _model
    if _model is not None:
        return _processor, _model
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    device, dtype = _inference_target(torch)
    processor = AutoProcessor.from_pretrained(MODEL)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(MODEL, dtype=dtype).to(device)
    model.eval()
    _processor, _model = processor, model
    return _processor, _model


def _unload():
    global _processor, _model
    was_cuda = _model is not None and _model.device.type == "cuda"
    _model = None
    _processor = None
    gc.collect()
    if not was_cuda:
        return
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _restore_dropped_characters(words: list[dict], text: str) -> list[dict]:
    """Keep transcript order and flag any spelling that shares a neighbour's time."""
    if not words or not text:
        return words
    def letters(value: str) -> str:
        return "".join(ch for ch in value if ch not in _PUNCT and not ch.isspace())

    tokens = [letters(str(w["text"])) for w in words]
    joined = "".join(tokens)
    transcript = letters(text)
    if not joined or not transcript or joined == transcript:
        return words
    owner: list[int] = []
    for i, token in enumerate(tokens):
        owner.extend([i] * len(token))
    parts = [[] for _ in words]
    matcher = difflib.SequenceMatcher(None, joined, transcript, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "insert":
            parts[owner[max(0, i1-1)]].append(transcript[j1:j2])
        else:
            # A substitution replaces the old spelling, never appends both variants.
            for offset, ch in enumerate(transcript[j1:j2]):
                index = i1 + offset * (i2 - i1) // (j2 - j1)
                parts[owner[index]].append(ch)
    out = []
    for w, token, pieces in zip(words, tokens, parts):
        value = "".join(pieces)
        if value == token:
            out.append(dict(w))
        elif value:
            out.append({**w, "text": value, "timing": "restored"})
    return out


@app.get("/health")
def health():
    # Health checks run during desktop startup, before importing PyTorch.
    model = _model
    device = str(model.device) if model is not None else DEVICE
    dtype = str(model.dtype).removeprefix("torch.") if model is not None else (
        "float32" if DEVICE == "cpu" else "auto"
    )
    return {"status": "ok", "loaded": model is not None, "device": device, "dtype": dtype,
            "speech_hints": sorted(_CODE_NAMES),
            "model": MODEL, "aligner": ALIGNER}


@app.post("/release")
def release():
    with _lock:
        _unload()
    return {"released": True}


@app.post("/transcribe")
async def transcribe(request: Request, audio: UploadFile = File(...), language: str | None = Form(None)):
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=422, detail="empty audio")
    code = _language_code(language)
    stopped = threading.Event()

    async def watch_disconnect():
        # FastAPI has consumed the multipart body. The next message on this
        # request is the disconnect when OptiCue closes a cancelled exchange.
        while (await request.receive())["type"] != "http.disconnect":
            pass
        stopped.set()

    watcher = asyncio.create_task(watch_disconnect())
    try:
        return await run_in_threadpool(_transcribe, data, code, audio.filename, stopped)
    finally:
        stopped.set()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


def _transcribe(data: bytes, code: str | None, filename: str | None, stopped: threading.Event):
    import torch
    from transformers import StoppingCriteria, StoppingCriteriaList

    class StopOnDisconnect(StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            return stopped.is_set()

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        with _lock:
            if stopped.is_set():
                return
            processor, model = _load()
            if stopped.is_set():
                return
            inputs = processor.apply_transcription_request(path, language=code, transcript_mode="verbatim")
            inputs = inputs.to(model.device, dtype=model.dtype)
            if stopped.is_set():
                return
            with torch.inference_mode():
                outputs = model.generate(**inputs, return_alignment_logits=True,
                                         stopping_criteria=StoppingCriteriaList([StopOnDisconnect()]))
            if stopped.is_set():
                return
            transcripts = processor.decode(outputs.sequences, skip_special_tokens=True,
                                           audio_chunk_index=inputs["audio_chunk_index"])
            timestamps = processor.align_word_timestamps(
                transcripts,
                outputs.alignment_logits,
                inputs["attention_mask"],
                language=code,
                audio_chunk_index=inputs["audio_chunk_index"],
            )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"speech model failed: {exc}") from exc
    finally:
        Path(path).unlink(missing_ok=True)
    text = transcripts[0] if transcripts else ""
    stamps = timestamps[0] if isinstance(timestamps, list) else timestamps
    words = []
    for c in (stamps or {}).get("chunks", []):
        ts = c.get("timestamp") or [None, None]
        if c.get("text") is None or ts[0] is None or ts[1] is None:
            continue
        words.append({"text": str(c["text"]), "start": float(ts[0]), "end": float(ts[1])})
    words = _restore_dropped_characters(words, text)
    print(f"cohere transcribed {Path(filename or 'audio').name}: language={code} chars={len(text)} words={len(words)}", flush=True)
    # The processor uses the chosen language as a hint. It does not report a
    # detected language when the user leaves that field empty.
    return {"language": _CODE_NAMES.get(code), "language_source": "requested" if code else "unknown",
            "model": MODEL, "aligner": ALIGNER, "text": text, "words": words}


def main():
    import uvicorn
    uvicorn.run(app, host=os.environ.get("SPEECH_HOST", "127.0.0.1"), port=PORT)


if __name__ == "__main__":
    main()
