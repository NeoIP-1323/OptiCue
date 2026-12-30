"""Test the installed API and FFmpeg from an isolated -Lab setup, without touching a running app."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time


def exercise():
    import httpx
    import socket
    import threading
    import uvicorn

    root = Path.cwd()
    filename = "THIRD_PARTY_NOTICES.txt"
    assert filename in (root / ".opticue-installed").read_text(encoding="utf-8").splitlines()[1:]
    notices = (root / filename).read_text(encoding="utf-8-sig")
    assert all(term in notices for term in ("Gemma 4", "Cohere Transcribe", "Ollama", "FFmpeg"))
    assert (root / "ffmpeg" / "LICENSE").is_file()
    sys.path.insert(0,str(root))
    os.environ.update(DATA_DIR=str(root/"data"),START_WORKER="true")
    os.environ["PATH"] = str(root/"ffmpeg/bin")+os.pathsep+os.environ["PATH"]
    from app.main import app
    sample=root/"output/demo/OptiCue-demo.mp4"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        host,port=sock.getsockname()
        server=uvicorn.Server(uvicorn.Config(app,log_level="error"))
        worker=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        worker.start()
        try:
            for _ in range(200):
                if server.started:break
                time.sleep(.1)
            with httpx.Client(base_url=f"http://{host}:{port}",trust_env=False,timeout=30) as client:
                meta=client.post("/api/v1/subtitle-tracks",files={"file":(sample.name,sample.read_bytes())}).raise_for_status().json()
                assert [t["language"] for t in meta["tracks"]]==["en","zh-Hans"]
                payload={"upload_token":meta["upload_token"],"subtitle_fingerprint":meta["fingerprint"],
                         "subtitle_stream":meta["tracks"][1]["index"],"target_language":"zh-Hant",
                         "review_mode":"off","research_enabled":"false"}
                job_id=client.post("/api/v1/jobs",data=payload).raise_for_status().json()["job_id"]
                for _ in range(200):
                    record=client.get("/api/v1/jobs/"+job_id).raise_for_status().json()
                    if record["status"] in ("done","failed"):break
                    time.sleep(.15)
                assert record["status"]=="done" and record["percent"]==100
                assert record["planned_stages"]==["reading-subtitles","converting-script"]
                for key in ["translated_srt","translated_vtt"]:
                    body=client.get(record["downloads"][key]).raise_for_status().text
                    assert body.count("-->")==4 and "車站見" in body
                print("Passed: detected 2 tracks, processed 4 cues, exported SRT and WebVTT at 100%.")
        finally:
            server.should_exit=True
            worker.join(8)


if __name__=="__main__":
    dest=Path(__file__).resolve().parents[1]/"output/build/Lab profile/OptiCue"
    if "--inside" in sys.argv:
        if Path.cwd().resolve()!=dest:
            raise RuntimeError("Refusing to run outside the isolated test profile")
        exercise()
    else:
        subprocess.run([dest/".venv/Scripts/python.exe","-I","-B",Path(__file__).resolve(),"--inside"],
                       cwd=dest,check=True,timeout=120)
