"""Offline checks for the Windows setup payload, downloads and recovery."""

import hashlib
import io
import re
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from installer import models, package, resources_setup as setup


@pytest.fixture
def transport(monkeypatch):
    request = Mock()
    monkeypatch.setitem(sys.modules, "truststore", SimpleNamespace(SSLContext=Mock()))
    monkeypatch.setattr(setup.urllib.request, "urlopen", request)
    monkeypatch.setattr(setup.time, "sleep", Mock())
    return request


def response(data, status=200):
    stream = io.BytesIO(data)
    stream.url = "https://example.invalid/tool.zip"
    stream.status = status
    stream.headers = {"Content-Length": str(len(data))}
    return stream


def test_resume_validates_then_reuses_complete_archive(tmp_path, transport):
    archive = tmp_path / "tool.zip"
    archive.with_suffix(".partial").write_bytes(b"start")
    transport.return_value = response(b"end", 206)
    expected = hashlib.sha256(b"startend").hexdigest()
    for _ in range(2):
        setup.download(transport.return_value.url, archive, expected, Mock(), Mock(), 20, "Tool")
    transport.assert_called_once()
    assert transport.call_args.args[0].get_header("Range") == "bytes=5-"
    assert archive.read_bytes() == b"startend"
    assert not archive.with_suffix(".partial").exists()


def test_bad_checksum_retries_without_publishing(tmp_path, transport):
    transport.side_effect = lambda *a, **kw: response(b"bad")
    archive = tmp_path / "tool.zip"
    with pytest.raises(RuntimeError, match="verify"):
        setup.download("https://example.invalid/tool.zip", archive, "0" * 64, Mock(), Mock(), 20, "Tool")
    assert transport.call_count == 3
    assert not archive.exists() and not archive.with_suffix(".partial").exists()


def test_cancellation_stops_transfer_without_retrying(tmp_path, transport):
    transport.return_value = response(b"unfinished")
    archive = tmp_path / "tool.zip"
    cancel = Mock(side_effect=[None, InterruptedError])
    with pytest.raises(InterruptedError):
        setup.download(transport.return_value.url, archive, "0" * 64, Mock(), cancel, 20, "Tool")
    transport.assert_called_once()
    assert not archive.exists()


@pytest.mark.parametrize("entry", ["../outside.txt", "C:/outside.txt", "file.txt:alternate"])
def test_extract_rejects_unsafe_names(tmp_path, entry):
    archive = tmp_path / "package.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(entry, "unexpected")
    with pytest.raises(ValueError, match="archive path"):
        setup.extract(archive, tmp_path / "install", Mock())
    assert not (tmp_path / "outside.txt").exists()


def test_resume_unpacks_missing_libraries_even_when_ollama_exe_exists(tmp_path, monkeypatch, transport):
    archive = tmp_path / ".runtime" / "ollama.zip"
    archive.parent.mkdir()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("ollama.exe", b"binary")
        bundle.writestr("lib/ollama/model.dll", b"library")
    monkeypatch.setattr(models, "OLLAMA_SHA256", setup.digest(archive))
    exe = tmp_path / "ollama" / "ollama.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"binary")
    assert models._ollama_exe(tmp_path, Mock(), Mock()) == exe
    assert (exe.parent / "lib/ollama/model.dll").read_bytes() == b"library"
    assert not archive.exists()
    transport.assert_not_called()


@pytest.mark.parametrize("gpu,expected", [
    ("580.01, 8.9", "cu128"), ("550.01, 8.9", "cpu"), ("580.01, 6.1", "cpu"),
    ("unknown", "cpu"), (None, "cpu"),
])
def test_torch_backend_checks_driver_and_hardware(monkeypatch, gpu, expected):
    monkeypatch.setattr(setup.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    probe = Mock(return_value=SimpleNamespace(stdout=gpu), side_effect=FileNotFoundError if gpu is None else None)
    monkeypatch.setattr(setup.subprocess, "run", probe)
    assert setup.torch_backend() == expected


def test_payload_contains_locked_dependencies_and_no_live_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(package.runpy, "run_path", lambda _: {"create_sample": lambda p: p.write_bytes(b"demo")})
    executable = tmp_path / "client.exe"
    executable.write_bytes(b"dummy")
    package.pack(setup.HERE.parent, executable, tmp_path)
    with ZipFile(tmp_path / "payload.zip") as payload:
        assert {"app/main.py", ".env.example", "installer/models.py", "OptiCue.exe"} <= set(payload.namelist())
        assert not any(n == ".env" or n.startswith(("data/", "logs/", ".git/")) for n in payload.namelist())
        assert b"truststore==" in payload.read("installer/api.lock")
        notices = payload.read("THIRD_PARTY_NOTICES.txt").decode("utf-8-sig").replace("\r\n", "\n")
        assert all(term in notices for term in ("Gemma 4", "Cohere Transcribe", "Ollama", "FFmpeg"))
        assert "](" not in notices.partition("Apache License 2.0\n")[0]
        for filename in ("Apache-2.0.txt", "Ollama-MIT.txt", "GPL-3.0.txt", "desktop.txt"):
            source = setup.HERE.parent / "docs" / "licenses" / filename
            assert source.read_text(encoding="utf-8") in notices
        for name in ("api", "speech", "cpu", "cu128"):
            text = payload.read(f"installer/{name}.lock").decode().replace("\r", "").replace("\\\n", "")
            lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
            assert lines and all(re.search(r"sha256[:=][0-9a-f]{64}\b", line) for line in lines)


def test_incomplete_notices_block_packaging(tmp_path):
    guide = tmp_path / "THIRD_PARTY_NOTICES.md"
    guide.write_text("# Third-party notices", encoding="utf-8")
    with pytest.raises(ValueError, match="Missing or unsafe notice"):
        package.offline_notices(tmp_path)
    guide.write_text(" ", encoding="utf-8")
    with pytest.raises(ValueError, match="Empty notice"):
        package.offline_notices(tmp_path)
