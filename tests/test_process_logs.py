"""Run against fresh test directories and streams, independent of live services."""
import io
import os
import re

import pytest

import launcher
from app import process_logs


def test_append_uses_utf8_local_timestamp_and_project_path(tmp_path, monkeypatch):
    project = tmp_path / "字幕"
    monkeypatch.setattr(launcher, "PROJECT", project)
    monkeypatch.chdir(tmp_path)
    launcher.log("測試")
    launcher.log("Second message")
    lines = (project / "logs" / "launcher.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d 測試", lines[0])
    assert lines[1].endswith(" Second message")
    assert not (tmp_path / "logs").exists()
    assert not (project / "launcher.log").exists()


def test_rolls_live_and_keeps_the_latest_three_complete_files(tmp_path, monkeypatch):
    monkeypatch.setattr(process_logs, "MAX_BYTES", 27)
    path = tmp_path / "logs" / "api.log"
    process_logs.consume(io.BytesIO("字幕\n".encode() + b"one\ntwo\nthree\nfour\nfive\n"), path)
    assert sorted(p.name for p in path.parent.iterdir()) == ["api.log", "api.log.1", "api.log.2", "api.log.3"]
    for filename, line in zip(["api.log", "api.log.1", "api.log.2", "api.log.3"], ["five", "four", "three", "two"]):
        assert (path.parent / filename).read_bytes()[20:] == (line + "\n").encode()


def test_crash_handle_rolls_before_registration(tmp_path, monkeypatch):
    monkeypatch.setattr(process_logs, "MAX_BYTES", 12)
    path = tmp_path / "desktop.crash.log"
    path.write_bytes(b"x" * 12)
    with process_logs.open_crash_log(path) as stream:
        stream.write(b"trace")
    assert path.read_bytes() == b"trace"
    assert (tmp_path / "desktop.crash.log.1").read_bytes() == b"x" * 12


def test_stream_redaction_and_bounded_record_handling(tmp_path):
    stream = io.BytesIO(
        b'Authorization: Bearer unsafe-value\n{"api_key": "unsafe-value"}\n'
        b'POST /v1?access_token=unsafe-value&ok=0\n'
        b'msg="server config" env="map[PORT:unsafe-value PATH:unsafe-value]"\n'
        b'TEST_SETTING=unsafe-value\ninvalid utf8 \xff\n'
        + b"x" * (process_logs.MAX_LINE * 3) + b"unsafe-value\nnext log line"
    )
    path = tmp_path / "ollama.log"
    process_logs.consume(stream, path)
    output = path.read_text(encoding="utf-8")
    assert "unsafe-value" not in output
    assert output.count("[private configuration omitted]") == 5
    assert "invalid utf8 \uFFFD" in output and "next log line" in output
    assert output.count("oversized") == 1 and len(output) < 4096


def test_writer_recovers_after_unavailable_directory(tmp_path):
    folder = tmp_path / "logs"
    folder.touch()
    path = folder / "speech.log"
    stream = io.BytesIO(b"a\nb\nc\n")
    process_logs.consume(stream, path)
    assert stream.tell() == len(stream.getvalue())
    folder.unlink()
    assert process_logs.append_log(path, "recovered")
    assert "recovered" in path.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows open file locks")
def test_reader_recovers_after_locked_log_without_losing_history(tmp_path, monkeypatch):
    monkeypatch.setattr(process_logs, "MAX_BYTES", 40)
    path = tmp_path / "launcher.log"
    path.write_bytes(b"a" * 40)
    old = tmp_path / "launcher.log.1"
    old.write_bytes(b"b" * 40)
    with path.open("rb"):
        assert not process_logs.append_log(path, "busy")
        assert old.read_bytes() == b"b" * 40
    assert process_logs.append_log(path, "ready")
    assert old.read_bytes() == b"a" * 40
    assert (tmp_path / "launcher.log.2").read_bytes() == b"b" * 40
