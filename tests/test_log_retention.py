"""Exercise retention on synthetic logs only."""
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.process_logs import append_log, prune_logs


NOW = datetime(2026, 6, 1, 13, 30, 0)


def record(age: float, body: str) -> bytes:
    stamp = (NOW - timedelta(days=age)).strftime("%Y-%m-%d %H:%M:%S")
    return f"{stamp} {body}\n".encode()


def test_mixed_log_expires_by_record_and_keeps_traceback(tmp_path):
    path = tmp_path / "api.log"
    trace = b"".join(record(9, t) for t in (
        "Traceback (most recent call last):", '  File "example.py", line 7',
        "    test()", "ValueError: missing audio"))
    active = record(3, "Service ready 測試")
    failed = record(29, 'POST /route HTTP/1.1" 503 Service unavailable')
    path.write_bytes(record(30, "ERROR expired") + failed + trace + record(7, "routine") + active)
    prune_logs(tmp_path, NOW)
    assert path.read_bytes() == failed + trace + active
    prune_logs(tmp_path, NOW)
    assert path.read_bytes() == failed + trace + active
    assert append_log(path, "still writable")


@pytest.mark.parametrize("name", ["speech.log", "launcher.log.1", "ollama.log.2", "api.log.3"])
def test_only_managed_log_files_expire(tmp_path, name):
    old = record(31, "ERROR: failed") + record(8, "ok")
    for keep in ["other.log", "api.log.4", "api.log.rotating", "ollama.owner", "monitor.json", "audio.wav"]:
        (tmp_path / keep).write_bytes(old)
    (tmp_path / name).write_bytes(old)
    prune_logs(tmp_path, NOW)
    assert not (tmp_path / name).exists()
    assert len(list(tmp_path.iterdir())) == 6
    assert all(p.read_bytes() == old for p in tmp_path.iterdir())


def test_crash_traces_use_month_and_preserve_untimestamped_history(tmp_path):
    path = tmp_path / "desktop.crash.log"
    path.write_bytes(b"Fatal Python error\n  thread 1\n")
    modified = (NOW - timedelta(days=29)).timestamp()
    os.utime(path, (modified, modified))
    prune_logs(tmp_path, NOW)
    assert path.read_bytes().endswith(b"thread 1\n")
    prune_logs(tmp_path, NOW + timedelta(days=1))
    assert not path.exists()


def test_failure_to_replace_keeps_original_and_no_partial_files(tmp_path, monkeypatch):
    path = tmp_path / "api.log"
    old = record(16, "info") + record(16, "level=ERROR")
    path.write_bytes(old)
    def locked(*args):
        raise PermissionError("locked")
    monkeypatch.setattr(Path, "replace", locked)
    prune_logs(tmp_path, NOW)
    assert path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [path]


def test_dont_touch_links(tmp_path, monkeypatch):
    path = tmp_path / "private"
    path.write_bytes(record(90, "expired"))
    alias = tmp_path / "launcher.log"
    try:
        alias.hardlink_to(path)
    except PermissionError:
        # Windows app containers may forbid creating hard links. Exercise the
        # same file metadata guard without depending on that OS privilege.
        import stat
        alias.write_bytes(path.read_bytes())
        real_stat = Path.stat
        def linked(file, *args, **kwargs):
            info = real_stat(file, *args, **kwargs)
            if file != alias:
                return info
            attrs = list(info)
            attrs[stat.ST_NLINK] = 2
            return os.stat_result(attrs)
        monkeypatch.setattr(Path, "stat", linked)
    prune_logs(tmp_path, NOW)
    assert alias.read_bytes() == path.read_bytes()
