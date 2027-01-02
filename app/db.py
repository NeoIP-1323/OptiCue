"""SQLite storage for jobs, cues, support documents, corrections, and monitor logs."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    percent REAL NOT NULL DEFAULT 0,
    failed_stage TEXT,
    error TEXT,
    title TEXT,
    target_language TEXT NOT NULL DEFAULT 'none',
    spoken_language TEXT,
    original_filename TEXT,
    media_path TEXT,
    planned_stages TEXT NOT NULL DEFAULT '[]',
    research_ran INTEGER NOT NULL DEFAULT 0,
    research_status TEXT,
    translation_made INTEGER NOT NULL DEFAULT 0,
    translation_skip_reason TEXT,
    needs_review INTEGER NOT NULL DEFAULT 0,
    quality TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cues (
    job_id TEXT NOT NULL,
    cue_id INTEGER NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    original_text TEXT NOT NULL,
    corrected_text TEXT,
    translated_text TEXT,
    PRIMARY KEY (job_id, cue_id)
);
CREATE TABLE IF NOT EXISTS background_documents (
    job_id TEXT PRIMARY KEY,
    document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    cue_id INTEGER,
    kind TEXT NOT NULL,
    original TEXT,
    corrected TEXT,
    reason TEXT,
    support_entry TEXT,
    pass_no INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS monitor_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    entry TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            cols = {row[1] for row in self._conn.execute("PRAGMA table_info(jobs)")}
            # Snapshot processing choices on the job so queued jobs survive later setting
            # changes and restarts. Legacy jobs keep the original full review behavior.
            for name, sql_type in {
                "requested_spoken_language": "TEXT",
                "research_enabled": "INTEGER NOT NULL DEFAULT 1",
                "audio_preprocessing": "INTEGER NOT NULL DEFAULT 1",
                "review_mode": "TEXT NOT NULL DEFAULT 'full'",
                "release_models": "INTEGER NOT NULL DEFAULT 0",
                "stage_detail": "TEXT",
                "source_signature": "TEXT",
                "media_is_local": "INTEGER NOT NULL DEFAULT 0",
                "attempt_at": "TEXT",
                "research_summary": "TEXT",
                "speech_info": "TEXT",
                "subtitle_stream": "INTEGER",
                "subtitle_fingerprint": "TEXT",
                "audio_stream": "INTEGER",
                "audio_position": "INTEGER",
                "audio_track_count": "INTEGER",
                "audio_fingerprint": "TEXT",
                "work_progress": "TEXT",
                "llm_model": "TEXT",
            }.items():
                if name not in cols:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {sql_type}")
            if "audio_preprocessing" not in cols:
                # Existing embedded jobs never ran the audio path.
                self._conn.execute("UPDATE jobs SET audio_preprocessing=0 WHERE subtitle_stream IS NOT NULL")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # jobs
    def create_job(self, job: dict[str, Any]) -> None:
        cols = ", ".join(job)
        marks = ", ".join("?" for _ in job)
        with self._lock:
            self._conn.execute(f"INSERT INTO jobs ({cols}) VALUES ({marks})", list(job.values()))
            self._conn.commit()

    def update_job(self, job_id: str, **fields: Any) -> bool:
        if not fields:
            return False
        fields["updated_at"] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            # A worker may already be committing progress or results when Stop arrives.
            changed = self._conn.execute(
                f"UPDATE jobs SET {sets} WHERE job_id = ? AND status != 'cancelled'", [*fields.values(), job_id]
            )
            self._conn.commit()
            return changed.rowcount == 1

    def cancel_job(self, job_id: str, attempt_at: str | None) -> dict[str, Any] | None:
        """Stop just the observed attempt. Keep its progress and all saved work."""
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE jobs SET status='cancelled', stage='cancelled', stage_detail=NULL,
                failed_stage=NULL, error=NULL, updated_at=?
                WHERE job_id=? AND attempt_at IS ? AND status IN ('queued','running')""",
                (now(), job_id, attempt_at),
            )
            return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def retry_job(self, job: dict[str, Any]) -> dict[str, Any] | None:
        """Only one caller can resume a particular stopped or failed attempt."""
        if job["status"] not in ("failed", "cancelled") or not job.get("source_signature"):
            return None
        # A user can resume, stop and resume again in the same second.
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        with self._lock, self._conn:
            changed = self._conn.execute(
                """UPDATE jobs SET status='queued', stage='uploaded',
                percent=CASE WHEN status='cancelled' THEN percent ELSE 0 END,
                error=NULL, failed_stage=NULL, work_progress=NULL, stage_detail=NULL,
                attempt_at=?, updated_at=?
                WHERE job_id=? AND status=? AND source_signature=? AND attempt_at IS ?""",
                (stamp, stamp, job["job_id"], job["status"], job["source_signature"], job["attempt_at"]),
            )
            return self.get_job(job["job_id"]) if changed.rowcount == 1 else None

    def queued_jobs(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id FROM jobs WHERE status = 'queued' ORDER BY created_at, rowid"
            ).fetchall()
        return [r["job_id"] for r in rows]

    def stage_history(self, review_mode: str, stages: list[str], audio_preprocessing: bool = True) -> list[dict]:
        """Only consider uninterrupted, comparable jobs. Do not read dialogue into memory."""
        try:
            with self._lock:
                rows = self._conn.execute("""
                    SELECT json_extract(quality, '$.stage_seconds') AS timings
                    FROM jobs WHERE status = 'done' AND review_mode = ? AND planned_stages = ?
                      AND audio_preprocessing = ?
                      AND json_valid(quality)
                      AND json_extract(quality, '$.checkpoints_reused') = 0
                      AND coalesce(json_extract(quality, '$.speech.reused_chunks'), 0) = 0
                      AND coalesce(json_extract(quality, '$.research_outcome'), '') <> 'cached'
                    ORDER BY rowid DESC LIMIT 12
                """, (review_mode, json.dumps(stages), int(audio_preprocessing))).fetchall()
            return [json.loads(r[0]) for r in rows if r[0]]
        except (sqlite3.OperationalError, ValueError, TypeError):
            # Older SQLite builds and old reports can lack JSON support.
            return []

    def unfinished_running(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("SELECT job_id FROM jobs WHERE status = 'running'").fetchall()
        return [r["job_id"] for r in rows]

    # cues
    def save_cues(self, job_id: str, cues: list[dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cues WHERE job_id = ?", (job_id,))
            self._conn.executemany(
                "INSERT INTO cues (job_id, cue_id, start, end, original_text, corrected_text) VALUES (?, ?, ?, ?, ?, ?)",
                [(job_id, c["id"], c["start"], c["end"], c["text"], c["text"]) for c in cues],
            )
            self._conn.commit()

    def replace_cues(self, job_id: str, cues: list[dict[str, Any]]) -> None:
        """Replace the job's cues, keeping original, corrected, and translated text."""
        with self._lock:
            self._conn.execute("DELETE FROM cues WHERE job_id = ?", (job_id,))
            self._conn.executemany(
                "INSERT INTO cues (job_id, cue_id, start, end, original_text, corrected_text, translated_text) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        job_id,
                        c["id"],
                        c["start"],
                        c["end"],
                        c.get("original_text") or c.get("text") or "",
                        c.get("corrected_text"),
                        c.get("translated_text"),
                    )
                    for c in cues
                ],
            )
            self._conn.commit()

    def get_cues(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cues WHERE job_id = ? ORDER BY cue_id", (job_id,)
            ).fetchall()
        return [
            {
                "id": r["cue_id"],
                "start": r["start"],
                "end": r["end"],
                "original_text": r["original_text"],
                "corrected_text": r["corrected_text"],
                "translated_text": r["translated_text"],
            }
            for r in rows
        ]

    def set_cue_text(self, job_id: str, cue_id: int, column: str, text: str) -> None:
        if column not in {"corrected_text", "translated_text"}:
            raise ValueError(column)
        with self._lock:
            self._conn.execute(
                f"UPDATE cues SET {column} = ? WHERE job_id = ? AND cue_id = ?", (text, job_id, cue_id)
            )
            self._conn.commit()

    def restart_attempt(self, job_id: str) -> None:
        """Rebuild derived rows on recovery, without duplicating past attempts."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM corrections WHERE job_id=?", (job_id,))
            self._conn.execute("DELETE FROM monitor_logs WHERE job_id=?", (job_id,))
            self._conn.execute("DELETE FROM background_documents WHERE job_id=?", (job_id,))

    # support document
    def save_background(self, job_id: str, document: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO background_documents (job_id, document) VALUES (?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET document = excluded.document",
                (job_id, json.dumps(document, ensure_ascii=False)),
            )
            self._conn.commit()

    def get_background(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT document FROM background_documents WHERE job_id = ?", (job_id,)
            ).fetchone()
        return json.loads(row["document"]) if row else None

    # corrections and flags
    def add_correction(self, job_id: str, item: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO corrections (job_id, cue_id, kind, original, corrected, reason, support_entry, pass_no) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    item.get("cue_id"),
                    item["kind"],
                    item.get("original"),
                    item.get("corrected"),
                    item.get("reason"),
                    item.get("support_entry"),
                    item.get("pass_no", 1),
                ),
            )
            self._conn.commit()

    def get_corrections(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT cue_id, kind, original, corrected, reason, support_entry, pass_no "
                "FROM corrections WHERE job_id = ? ORDER BY cue_id, id",
                (job_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def remap_cue_diagnostics(self, job_id: str, mapping: dict[int, int]) -> None:
        """Keep earlier name checks and flags attached to the final speech cues."""
        if not mapping:
            return
        from .reflow import remap_diagnostic

        with self._lock, self._conn:
            # Address immutable row IDs so a shifted number is never mapped twice.
            rows = self._conn.execute("SELECT id, cue_id FROM corrections WHERE job_id=?", (job_id,)).fetchall()
            self._conn.executemany(
                "UPDATE corrections SET cue_id=? WHERE id=?",
                [(mapping[c], row_id) for row_id, c in rows if c in mapping and mapping[c] != c],
            )
            rows = self._conn.execute("SELECT id, entry FROM monitor_logs WHERE job_id=?", (job_id,)).fetchall()
            for row_id, raw in rows:
                entry = json.loads(raw)
                updated = remap_diagnostic(entry, mapping)
                if updated != entry:
                    self._conn.execute("UPDATE monitor_logs SET entry=? WHERE id=?",
                                       (json.dumps(updated, ensure_ascii=False), row_id))

    # monitor
    def add_monitor(self, job_id: str, entry: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO monitor_logs (job_id, created_at, entry) VALUES (?, ?, ?)",
                (job_id, now(), json.dumps(entry, ensure_ascii=False)),
            )
            self._conn.commit()

    def get_monitor(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id, created_at, entry FROM monitor_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            item = json.loads(r["entry"])
            item["job_id"] = r["job_id"]
            item["time"] = r["created_at"]
            out.append(item)
        return out
