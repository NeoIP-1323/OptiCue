# syntax=docker/dockerfile:1
# Match the desktop Python minor version and its x86-64 voice detector.
FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 subtitle \
    && useradd --uid 10001 --gid subtitle --no-create-home --shell /usr/sbin/nologin subtitle \
    && install -d -o subtitle -g subtitle /data

WORKDIR /srv
COPY requirements.txt docker/constraints.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install -c constraints.txt -r requirements.txt \
    && python -m pip check

COPY docker/entrypoint.py /usr/local/bin/subtitle-entrypoint.py
COPY app ./app
USER 10001:10001

# Fail at build time if the API, its static files or either media tool is missing.
RUN ffmpeg -version >/dev/null && ffprobe -version >/dev/null \
    && test -s app/static/index.html && test -s app/static/app.js && test -s app/static/style.css \
    && START_WORKER=false python -c "import os,tempfile; d=tempfile.TemporaryDirectory(); os.environ['DATA_DIR']=d.name; import app.main, pykakasi, opencc" \
    && python -c "import platform; from app.dialogue import _detector; assert platform.machine() != 'x86_64' or _detector() is not None, 'Silero failed to load'"

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["/usr/local/bin/python", "-I", "-c", "import http.client; c=http.client.HTTPConnection('127.0.0.1',8000,timeout=3); c.request('GET','/api/v1/health'); raise SystemExit(c.getresponse().status != 200)"]

# Each API instance owns one queue worker and one SQLite database.
ENTRYPOINT ["/usr/local/bin/python", "-I", "/usr/local/bin/subtitle-entrypoint.py"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
