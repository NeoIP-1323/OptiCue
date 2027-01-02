"""Model selection against a simulated Ollama. No real model or service is used."""
import hashlib
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import now
from app.model_library import ModelLibrary, file_problem, ollama_name
from conftest import upload

GGUF = b"GGUF" + (3).to_bytes(4, "little") + b"weights" * 50


class Ollama:
    """The few endpoints used to list, import and inspect models."""

    def __init__(self):
        self.models = {"base:12b": ["completion"], "small:latest": ["completion"]}
        self.blobs = {}
        self.calls = []
        self.online = True
        self.create_status = 200
        self.new_abilities = ["completion"]

    def handle(self, method, url, **kwargs):
        request = httpx.Request(method, url)
        path = request.url.path
        self.calls.append((method, path))
        if not self.online:
            raise httpx.ConnectError("offline", request=request)
        body, status = {}, 200
        if path == "/api/tags":
            body = {"models": [{"name": n, "size": 2_000_000_000} for n in self.models]}
        elif path == "/api/ps":
            body = {"models": [{"name": "base:12b"}]}
        elif path == "/api/show":
            name = kwargs["json"]["model"]  # Ollama also accepts a name without :latest.
            abilities = self.models.get(name) or self.models.get(name + ":latest")
            status, body = (200, {"capabilities": abilities}) if abilities else (404, {})
        elif path.startswith("/api/blobs/"):
            name = path.rsplit("/", 1)[1]
            if method == "HEAD":
                status = 200 if name in self.blobs else 404
            else:
                data = b"".join(kwargs["content"])
                assert name == "sha256:" + hashlib.sha256(data).hexdigest()
                assert kwargs["headers"]["Content-Length"] == str(len(data))
                self.blobs[name], status = data, 201
        elif path == "/api/create":
            status = self.create_status
            if status == 200:
                assert set(kwargs["json"]["files"].values()) <= set(self.blobs)
                self.models[kwargs["json"]["model"]] = self.new_abilities
        elif path == "/api/delete":
            self.models.pop(kwargs["json"]["model"])
        else:
            raise AssertionError(path)
        return httpx.Response(status, json=body, request=request)


@pytest.fixture
def ollama(monkeypatch):
    server = Ollama()
    for method in ("get", "post", "head"):
        monkeypatch.setattr(httpx, method, lambda url, _m=method.upper(), **kw: server.handle(_m, url, **kw))
    monkeypatch.setattr(httpx, "request", server.handle)
    return server


@pytest.fixture
def open_library(tmp_path):
    def _open():
        settings = Settings(data_dir=tmp_path / "data", llm_model="base:12b")
        return ModelLibrary(settings, tmp_path / "models" / "llm")
    return _open


def finish(library):
    deadline = time.time() + 10
    while library.describe()["task"]["state"] == "running":
        assert time.time() < deadline
        time.sleep(0.01)
    return library.describe()


def test_lists_ollama_models_and_explains_unusable_files(open_library, ollama):
    library = open_library()
    assert library.folder.is_dir()
    for name, data in {
        "Good.gguf": GGUF, "broken.gguf": b"GGUF", "weights.safetensors": b"data", "notes.txt": b"text",
        "mmproj-vision.gguf": GGUF, "big-00001-of-00002.gguf": GGUF,
    }.items():
        (library.folder / name).write_bytes(data)
    view = library.describe()
    assert view["current"] == "ollama:base:12b" and view["loaded"] is True
    rows = {m["id"]: m for m in view["models"]}
    assert rows["ollama:base:12b"]["default"] and rows["ollama:small"]["ready"]
    assert rows["file:Good.gguf"]["problem"] is None and not rows["file:Good.gguf"]["ready"]
    assert "GGUF" in rows["file:weights.safetensors"]["problem"]
    for name in ("broken.gguf", "mmproj-vision.gguf", "big-00001-of-00002.gguf"):
        assert rows["file:" + name]["problem"]
    assert "file:notes.txt" not in rows


def test_choice_survives_restart_and_default_follows_configuration(open_library, ollama):
    library = open_library()
    assert library.select("ollama:small")
    reopened = open_library()
    assert reopened.settings.llm_model == "small"
    assert reopened.select("ollama:base:12b")
    assert json.loads(reopened.path.read_text())["selected"] == ""
    assert open_library().settings.llm_model == "base:12b"
    reopened.path.write_text("[damaged", encoding="utf-8")
    assert open_library().settings.llm_model == "base:12b"


def test_gguf_is_imported_once_then_reused_even_after_deleting_the_file(open_library, ollama):
    library = open_library()
    source = library.folder / "My Model Q4.gguf"
    source.write_bytes(GGUF)
    assert library.select("file:My Model Q4.gguf") is False
    view = finish(library)
    assert view["task"]["state"] == "done"
    assert view["current"] == "file:My Model Q4.gguf"
    model = library.settings.llm_model
    assert model == ollama_name("My Model Q4.gguf") and model in ollama.models
    assert sum(m["ready"] for m in view["models"]) == 3  # No duplicate Ollama row.
    ollama.calls.clear()
    assert library.select("ollama:small") and library.select("file:My Model Q4.gguf")
    assert ("POST", "/api/create") not in ollama.calls
    source.write_bytes(GGUF + b"new version")
    assert not next(m for m in library.describe()["models"] if m["source"] == "folder")["ready"]
    source.unlink()
    assert open_library().describe()["current"] == "ollama:" + model


@pytest.mark.parametrize("problem", ["rejected", "embedding", "offline"])
def test_failed_import_keeps_the_previous_model(open_library, ollama, problem):
    library = open_library()
    (library.folder / "new.gguf").write_bytes(GGUF)
    if problem == "rejected":
        ollama.create_status = 400
    elif problem == "embedding":
        ollama.new_abilities = ["embedding"]
    else:
        original = ollama.handle

        def drop(method, url, **kw):
            if "/api/blobs/" in url:
                raise httpx.ReadError("connection lost")
            return original(method, url, **kw)
        ollama.handle = drop
    library.select("file:new.gguf")
    view = finish(library)
    assert view["task"]["state"] == "failed" and view["task"]["error"]
    assert library.settings.llm_model == "base:12b"
    assert not any(name.startswith("opticue/") for name in ollama.models)


def test_rejects_unknown_paths_and_reports_missing_models(open_library, ollama, tmp_path):
    library = open_library()
    (tmp_path / "outside.gguf").write_bytes(GGUF)
    for choice in ("file:../../outside.gguf", "file:" + str(tmp_path / "outside.gguf"), "ollama:absent"):
        with pytest.raises(RuntimeError, match="no longer available"):
            library.select(choice)
    library.select("ollama:small")
    del ollama.models["small:latest"]
    view = library.describe()
    assert view["current"] == "ollama:small" and "No longer installed" in view["models"][0]["problem"]
    ollama.online = False
    view = library.describe()
    assert not view["reachable"] and view["current_name"] == "small"
    with pytest.raises(RuntimeError, match="Ollama"):
        library.select("ollama:base:12b")


def test_not_enough_disk_space_stops_before_copying(open_library, ollama, monkeypatch):
    library = open_library()
    (library.folder / "large.gguf").write_bytes(GGUF)
    monkeypatch.setattr("app.model_library.shutil.disk_usage", lambda path: type("Usage", (), {"free": 1000}))
    library.select("file:large.gguf")
    assert "free" in finish(library)["task"]["error"]
    assert not ollama.blobs


def test_names_are_valid_and_distinct(tmp_path):
    assert ollama_name("qwen3-8b-q4_k_m.gguf") == "opticue/qwen3-8b-q4_k_m"
    names = {ollama_name(n) for n in ("模型.gguf", "翻譯.gguf", "a b.gguf", "a-b.gguf", "folder/a-b.gguf")}
    assert len(names) == 5
    assert all(n.isascii() and " " not in n and n.count("/") == 1 for n in names)
    assert file_problem(tmp_path / "missing.gguf")


def test_api_is_local_only_and_jobs_keep_their_model(make_client, sample_video, ollama, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    app = make_client(START_WORKER="false", LLM_PROVIDER="ollama", LLM_MODEL="base:12b",
                      OLLAMA_URL="http://127.0.0.1:11434").app
    db, pipeline = app.state.db, app.state.pipeline
    with TestClient(app, client=("192.0.2.1", 61000)) as remote:
        assert remote.get("/api/v1/models").status_code == 403
        assert remote.post("/api/v1/models/select", json={"id": "ollama:small"}).status_code == 403
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        created = upload(local, sample_video, target="en")
        job_id = created.json()["job_id"]
        assert db.get_job(job_id)["llm_model"] == "base:12b"
        busy = local.post("/api/v1/models/select", json={"id": "ollama:small"})
        assert busy.status_code == 409 and "current job" in busy.json()["detail"]
        db.update_job(job_id, status="failed", updated_at=now())
        changed = local.post("/api/v1/models/select", json={"id": "ollama:small"}).json()
        assert changed["current"] == "ollama:small"
        assert local.get("/api/v1/health").json()["llm_model"] == "small"
        assert local.get(f"/api/v1/jobs/{job_id}").json()["language_model"] == "base:12b"
        with pipeline.generation_context(db.get_job(job_id)):
            assert pipeline.llm.model == "base:12b"
        with pipeline.generation_context({}):
            assert pipeline.llm.model == "small"
        # Resume never swaps the model behind saved work.
        del ollama.models["base:12b"]
        retry = local.post(f"/api/v1/jobs/{job_id}/retry")
        assert retry.status_code == 503 and "base:12b" in retry.json()["detail"]


def test_other_providers_are_read_only(make_client, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    app = make_client(START_WORKER="false", LLM_PROVIDER="openai", LLM_MODEL="hosted").app
    with TestClient(app, client=("127.0.0.1", 50000)) as local:
        view = local.get("/api/v1/models").json()
        assert view["current_name"] == "hosted" and not view["selectable"] and view["models"] == []
        assert local.post("/api/v1/models/select", json={"id": "ollama:x"}).status_code == 409
    assert not (tmp_path / "models").exists()
