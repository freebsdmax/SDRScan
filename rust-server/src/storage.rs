// SPDX-License-Identifier: GPL-3.0-or-later
//! SQLite metadata storage plus the recording file layout. Port of storage.py.
use crate::models::RecordingInfo;
use chrono::{DateTime, TimeZone, Utc};
use rusqlite::{params, Connection};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

const SCHEMA: &str = "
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
  path        TEXT NOT NULL,
  wideband    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_started ON recordings(started_ms DESC);
";

pub struct Storage {
    conn: Mutex<Connection>,
    pub audio_dir: PathBuf,
}

fn row_to_info(row: &rusqlite::Row<'_>) -> rusqlite::Result<RecordingInfo> {
    let started_ms: i64 = row.get("started_ms")?;
    let ended_ms: Option<i64> = row.get("ended_ms")?;
    let ts = |ms: i64| Utc.timestamp_millis_opt(ms).single().unwrap_or_else(Utc::now);
    Ok(RecordingInfo {
        id: row.get("id")?,
        sdr: row.get("sdr")?,
        freq: row.get::<_, i64>("freq")? as u64,
        mode: row.get("mode")?,
        name: row.get("name")?,
        started_at: ts(started_ms),
        ended_at: ended_ms.map(ts),
        duration_ms: row.get("duration_ms")?,
        peak_snr: row.get("peak_snr")?,
        rssi: row.get("rssi")?,
        codec: row.get("codec")?,
        sample_rate: row.get::<_, i64>("sample_rate")? as u32,
        channels: row.get::<_, i64>("channels")? as u32,
        size_bytes: row.get::<_, i64>("size_bytes")? as u64,
        path: row.get("path")?,
        wideband: row.get::<_, i64>("wideband").unwrap_or(0) != 0,
    })
}

impl Storage {
    pub fn open(db_path: &Path, audio_dir: &Path) -> rusqlite::Result<Self> {
        if let Some(parent) = db_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let _ = std::fs::create_dir_all(audio_dir);
        let conn = Connection::open(db_path)?;
        conn.execute_batch(SCHEMA)?;
        // Existing databases created before the wideband flag was persisted.
        let _ = conn.execute(
            "ALTER TABLE recordings ADD COLUMN wideband INTEGER NOT NULL DEFAULT 0",
            [],
        );
        Ok(Self { conn: Mutex::new(conn), audio_dir: audio_dir.to_path_buf() })
    }

    pub fn add(&self, rec: &RecordingInfo) {
        let conn = self.conn.lock().unwrap();
        let _ = conn.execute(
            "INSERT OR REPLACE INTO recordings
             (id, sdr, freq, mode, name, started_ms, ended_ms, duration_ms, peak_snr, rssi, codec, sample_rate, channels, size_bytes, path, wideband)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            params![
                rec.id,
                rec.sdr,
                rec.freq as i64,
                rec.mode,
                rec.name,
                rec.started_at.timestamp_millis(),
                rec.ended_at.map(|d| d.timestamp_millis()),
                rec.duration_ms,
                rec.peak_snr,
                rec.rssi,
                rec.codec,
                rec.sample_rate as i64,
                rec.channels as i64,
                rec.size_bytes as i64,
                rec.path,
                if rec.wideband { 1i64 } else { 0i64 },
            ],
        );
    }

    pub fn delete(&self, rec_id: &str) -> bool {
        let path: Option<String> = {
            let conn = self.conn.lock().unwrap();
            let row = conn
                .query_row("SELECT path FROM recordings WHERE id = ?", params![rec_id], |r| r.get(0))
                .ok();
            if row.is_some() {
                let _ = conn.execute("DELETE FROM recordings WHERE id = ?", params![rec_id]);
            }
            row
        };
        let Some(path) = path else { return false };
        let _ = std::fs::remove_file(path);
        true
    }

    pub fn get(&self, rec_id: &str) -> Option<RecordingInfo> {
        let conn = self.conn.lock().unwrap();
        conn.query_row("SELECT * FROM recordings WHERE id = ?", params![rec_id], row_to_info).ok()
    }

    pub fn list(&self, since_ms: Option<i64>, limit: i64) -> Vec<RecordingInfo> {
        let limit = limit.clamp(1, 2000);
        let conn = self.conn.lock().unwrap();
        let mut out = Vec::new();
        let map = |r: &rusqlite::Row<'_>| row_to_info(r);
        let res: Vec<RecordingInfo> = if let Some(since) = since_ms.filter(|v| *v != 0) {
            let mut stmt = match conn.prepare("SELECT * FROM recordings WHERE started_ms > ? ORDER BY started_ms DESC LIMIT ?") {
                Ok(s) => s,
                Err(_) => return out,
            };
            let rows = stmt.query_map(params![since, limit], map);
            rows.map(|it| it.filter_map(|r| r.ok()).collect()).unwrap_or_default()
        } else {
            let mut stmt = match conn.prepare("SELECT * FROM recordings ORDER BY started_ms DESC LIMIT ?") {
                Ok(s) => s,
                Err(_) => return out,
            };
            let rows = stmt.query_map(params![limit], map);
            rows.map(|it| it.filter_map(|r| r.ok()).collect()).unwrap_or_default()
        };
        out.extend(res);
        out
    }

    pub fn count(&self) -> i64 {
        let conn = self.conn.lock().unwrap();
        conn.query_row("SELECT COUNT(*) FROM recordings", [], |r| r.get(0)).unwrap_or(0)
    }

    pub fn purge(&self, retention_hours: u64) -> usize {
        let cutoff_ms = (Utc::now().timestamp_millis() as i64) - (retention_hours as i64) * 3_600_000;
        let rows: Vec<(String, String)> = {
            let conn = self.conn.lock().unwrap();
            let mut stmt = match conn.prepare("SELECT id, path FROM recordings WHERE started_ms < ?") {
                Ok(s) => s,
                Err(_) => return 0,
            };
            let collected: Vec<(String, String)> = stmt
                .query_map(params![cutoff_ms], |r| Ok((r.get(0)?, r.get(1)?)))
                .map(|it| it.filter_map(|r| r.ok()).collect())
                .unwrap_or_default();
            for (id, _) in &collected {
                let _ = conn.execute("DELETE FROM recordings WHERE id = ?", params![id]);
            }
            collected
        };
        for (_, path) in &rows {
            let _ = std::fs::remove_file(path);
        }
        rows.len()
    }
}

pub fn now_utc() -> DateTime<Utc> {
    Utc::now()
}
