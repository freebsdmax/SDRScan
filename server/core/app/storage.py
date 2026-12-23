# SPDX-License-Identifier: GPL-3.0-or-later
"""SQLite metadata storage plus the recording file layout."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from .models import RecordingInfo

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
  id          TEXT PRIMARY KEY,
  sdr         TEXT NOT NULL,
  freq        INTEGER NOT NULL,
  mode        TEXT NOT NULL,
  name        TEXT,
  started_ms  INTEGER NOT NULL,
  ended_ms    INTEGER,
  duration_ms INTEGER NOT NULL DEFAULT 0,
  peak_snr    REAL,
  rssi        REAL,
  codec       TEXT NOT NULL,
  sample_rate INTEGER NOT NULL,
  channels    INTEGER NOT NULL DEFAULT 1,
  size_bytes  INTEGER NOT NULL DEFAULT 0,
  path        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_started ON recordings(started_ms DESC);
"""


def _to_info(row: sqlite3.Row) -> RecordingInfo:
    return RecordingInfo(
        id=row["id"],
        sdr=row["sdr"],
        freq=row["freq"],
        mode=row["mode"],
        name=row["name"],
        started_at=datetime.fromtimestamp(row["started_ms"] / 1000, tz=timezone.utc),
        ended_at=(
            datetime.fromtimestamp(row["ended_ms"] / 1000, tz=timezone.utc)
            if row["ended_ms"] is not None
            else None
        ),
        duration_ms=row["duration_ms"],
        peak_snr=row["peak_snr"],
        rssi=row["rssi"],
        codec=row["codec"],
        sample_rate=row["sample_rate"],
        channels=row["channels"],
        size_bytes=row["size_bytes"],
        path=row["path"],
    )


class Storage:
    def __init__(self, db_path: Path, audio_dir: Path) -> None:
        self.db_path = db_path
        self.audio_dir = audio_dir
        self._lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        audio_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    # -- writes ---------------------------------------------------------
    def add(self, rec: RecordingInfo) -> None:
        started_ms = int(rec.started_at.timestamp() * 1000)
        ended_ms = int(rec.ended_at.timestamp() * 1000) if rec.ended_at else None
        with self._lock:
            self._conn.execute(
                """INSERT OR REPLACE INTO recordings
                   (id, sdr, freq, mode, name, started_ms, ended_ms, duration_ms,
                    peak_snr, rssi, codec, sample_rate, channels, size_bytes, path)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    rec.id, rec.sdr, rec.freq, rec.mode, rec.name, started_ms,
                    ended_ms, rec.duration_ms, rec.peak_snr, rec.rssi, rec.codec,
                    rec.sample_rate, rec.channels, rec.size_bytes, rec.path,
                ),
            )
            self._conn.commit()

    def delete(self, rec_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT path FROM recordings WHERE id = ?", (rec_id,)
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM recordings WHERE id = ?", (rec_id,))
            self._conn.commit()
        Path(row["path"]).unlink(missing_ok=True)
        return True

    # -- reads ----------------------------------------------------------
    def get(self, rec_id: str) -> RecordingInfo | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recordings WHERE id = ?", (rec_id,)
            ).fetchone()
        return _to_info(row) if row else None

    def list(self, since_ms: int | None = None, limit: int = 200) -> list[RecordingInfo]:
        limit = max(1, min(int(limit), 2000))
        sql = "SELECT * FROM recordings"
        params: list[object] = []
        if since_ms:
            sql += " WHERE started_ms > ?"
            params.append(int(since_ms))
        sql += " ORDER BY started_ms DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_to_info(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM recordings").fetchone()
        return int(row["n"])

    # -- maintenance ----------------------------------------------------
    def purge(self, retention_hours: int) -> int:
        cutoff_ms = int(
            (datetime.now(timezone.utc).timestamp() - retention_hours * 3600) * 1000
        )
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, path FROM recordings WHERE started_ms < ?", (cutoff_ms,)
            ).fetchall()
            for row in rows:
                self._conn.execute("DELETE FROM recordings WHERE id = ?", (row["id"],))
            self._conn.commit()
        for row in rows:
            Path(row["path"]).unlink(missing_ok=True)
        return len(rows)
