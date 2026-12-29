"""Windows dependency installation. Invoked by the Windows installer with -I."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
FFMPEG = "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip"
FFMPEG_SHA = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"


def report(percent, stage, detail):
    print("STEP", percent, stage, detail.replace("\n", " ")[:145], sep="|", flush=True)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def download(url, destination, sha256, report, cancelled, percent, label):
    """Use only complete, verified archives. Retry interrupted transfers with HTTP Range."""
    if destination.is_file() and digest(destination) == sha256:
        return
    import truststore
    tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    part = destination.with_suffix(".partial")
    for attempt in range(3):
        cancelled()
        offset = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": "OptiCue-Setup/2.1"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60, context=tls) as src:
                if not src.url.startswith("https://"):
                    raise ValueError("Insecure download")
                if src.status != 206:
                    offset = 0
                expected = int(src.headers.get("Content-Length", 0)) + offset
                mark = 0
                with part.open("ab" if offset else "wb") as dest:
                    while chunk := src.read(512 * 1024):
                        cancelled()
                        dest.write(chunk)
                        if time.monotonic() >= mark:
                            amount = f"{dest.tell()/1048576:.1f} MB"
                            if expected:
                                amount += f" of {expected/1048576:.1f} MB"
                            report(percent, label, "Downloading " + amount)
                            mark = time.monotonic() + .5
            if digest(part) == sha256:
                part.replace(destination)
                return
            part.unlink(missing_ok=True)
            raise OSError("Checksum mismatch")
        except InterruptedError:
            raise
        except OSError as exc:
            if getattr(exc, "code", None) == 416:
                part.unlink(missing_ok=True)
            if attempt == 2:
                raise RuntimeError(f"Could not download and verify {label}. Check your connection and retry.") from exc
            time.sleep(2 ** attempt)


def extract(archive, dest, cancelled):
    with zipfile.ZipFile(archive) as files:
        for item in files.infolist():
            cancelled()
            path = dest / item.filename
            if ":" in item.filename or not path.resolve().is_relative_to(dest.resolve()):
                raise ValueError("Unexpected archive path")
            files.extract(item, dest)


def command(args, cwd, cancelled, *, env=None, task="Installing components"):
    cancelled()
    with subprocess.Popen([str(a) for a in args], cwd=cwd, env=env,
                          creationflags=subprocess.CREATE_NO_WINDOW) as process:
        try:
            while process.poll() is None:
                cancelled()
                time.sleep(.2)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise RuntimeError(f"{task} failed. See the setup log for details.")


def torch_backend():
    # Older drivers and unsupported GPU generations use the CPU wheel.
    tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/nvidia-smi.exe"
    try:
        result = subprocess.run([tool, "--query-gpu=driver_version,compute_cap", "--format=csv,noheader"],
                                capture_output=True, text=True, timeout=8,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        driver, compute = result.stdout.splitlines()[0].split(",")
        if int(driver.split(".")[0]) >= 572 and 7.5 <= float(compute) <= 12.1:
            return "cu128"
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        pass
    return "cpu"


def media(root, cancelled):
    runtime = root / ".runtime"
    archive = runtime / "ffmpeg.zip"
    dest = root / "ffmpeg"
    report(28, "Installing FFmpeg and FFprobe", "Preparing video, audio and subtitle track support.")
    hashes = {"ffmpeg.exe":"ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07",
              "ffprobe.exe":"df0199f606faa88e9ad192732a7c3987acfb647663534c297772e17730611a08"}
    if (dest / "LICENSE").is_file() and all((dest / "bin" / n).is_file() and digest(dest / "bin" / n) == h for n,h in hashes.items()):
        return
    download(FFMPEG, archive, FFMPEG_SHA, report, cancelled, 28, "FFmpeg and FFprobe")
    with zipfile.ZipFile(archive) as bundle:
        for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE"):
            entry = next(n for n in bundle.namelist() if n.endswith("/"+name))
            target = dest / ("bin" if name.endswith(".exe") else "") / name
            target.parent.mkdir(exist_ok=True, parents=True)
            cancelled()
            with bundle.open(entry) as src, target.with_suffix(".part").open("wb") as out:
                shutil.copyfileobj(src, out)
            target.with_suffix(".part").replace(target)
    for name in ("ffmpeg.exe","ffprobe.exe"):
        command([dest / "bin" / name, "-version"], root, cancelled, task=f"Checking {name}")
    archive.unlink()


def install(root, ai):
    runtime = root / ".runtime"
    uv = runtime / "uv.exe"
    def cancelled():
        if (runtime / "stop").is_file():
            raise InterruptedError("Setup cancelled")

    def environment(folder, lock):
        venv = root / folder
        command([uv, "venv", "--no-config", "--allow-existing", "--python", sys.executable, venv], root, cancelled,
                task="Preparing the Python environment")
        python = venv / "Scripts/python.exe"
        if not python.with_name("pythonw.exe").is_file():
            raise RuntimeError("Python's Windows launcher is missing. Run setup again.")
        packages(python, lock)
        return python

    def packages(python, lock):
        args = [uv, "pip", "install", "--no-config", "--python", python, "--only-binary", ":all:",
                "--no-deps", "--require-hashes", "--reinstall", "--index-url", "https://pypi.org/simple",
                "-r", HERE / (lock + ".lock")]
        task = "Installing " + lock + " dependencies"
        if (root / ".opticue-installed").is_file():
            # A repair can reuse the installer cache, including the multi-GB GPU wheel.
            try:
                command([*args, "--offline"], root, cancelled, task=task)
                return
            except RuntimeError:
                cancelled()
        command(args, root, cancelled, task=task)

    def verify(python):
        command([uv,"pip","check","--no-config","--python",python],root,cancelled,task="Verifying dependencies")

    report(17,"Installing the subtitle service","Setting up local processing and language tools.")
    api = environment(".venv", "api")
    verify(api)
    sys.path.insert(0,str(root / ".venv/Lib/site-packages"))
    media(root, cancelled)
    report(37,"Checking the subtitle service","Testing imports using an isolated data folder.")
    command([api, "-I","-B","-c",
             "import os,sys,tempfile; sys.path.insert(0,sys.argv[1]); "
             "os.environ['DATA_DIR']=tempfile.mkdtemp(dir=sys.argv[1]); os.environ['START_WORKER']='false'; "
             "import uvicorn,app.main,opencc,pykakasi,silero_vad_lite; assert app.main.app",
             HERE.parent], HERE.parent, cancelled, task="Starting the subtitle API")
    if ai:
        report(41,"Setting up speech recognition","Installing the speech service in a separate Python environment.")
        speech = environment(".venv-cohere","speech")
        kind = torch_backend()
        desc = "NVIDIA CUDA" if kind=="cu128" else "CPU"
        report(47,"Installing PyTorch for "+desc,"Large downloads may take several minutes. Keep setup open.")
        packages(speech,kind)
        verify(speech)
        report(55,"Checking speech recognition","Testing the speech server and audio libraries.")
        command([speech,"-I","-B","-c",
                 "import sys; sys.path.insert(0,sys.argv[1]); import speech_server.cohere_server,torch,torchaudio,transformers",
                 HERE.parent],HERE.parent,cancelled,task="Testing PyTorch and the speech service")
        sys.path.insert(0,str(HERE))
        from models import prepare_models
        prepare_models(root, speech, report, cancelled)
    cancelled()


if __name__ == "__main__":
    import traceback
    try:
        install(Path.cwd(), "--ai" in sys.argv)
    except Exception as exc:
        traceback.print_exc()
        print("ERROR|"+(str(exc) if isinstance(exc,RuntimeError) else "The installation could not finish. See the setup log for details."),flush=True)
        raise SystemExit(1)
