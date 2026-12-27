// SPDX-License-Identifier: GPL-3.0-or-later
//! Data models shared by the API, scanner engine and client (port of models.py).
use chrono::{DateTime, SecondsFormat, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const MODES: [&str; 9] = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"];
pub fn valid_mode(m: &str) -> bool {
    MODES.contains(&m)
}

fn default_kind() -> String {
    "freq".into()
}
fn default_step() -> u64 {
    12_500
}
fn default_mode() -> String {
    "nfm".into()
}
fn default_true() -> bool {
    true
}
fn default_name() -> String {
    "default".into()
}
fn default_squelch() -> f64 {
    8.5
}
fn default_min_signal() -> u64 {
    400
}
fn default_hang() -> u64 {
    1200
}
fn default_settle() -> u64 {
    60
}
fn default_measure() -> u64 {
    80
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ScanEntry {
    #[serde(default = "default_kind")]
    pub kind: String,
    #[serde(default)]
    pub freq: Option<u64>,
    #[serde(default)]
    pub start: Option<u64>,
    #[serde(default)]
    pub end: Option<u64>,
    #[serde(default = "default_step")]
    pub step: u64,
    #[serde(default = "default_mode")]
    pub mode: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default = "default_true")]
    pub enabled: bool,
    /// Full-span "band search": for a single frequency entry, listen to the
    /// whole receiver span around `freq` and record any signal found there.
    /// Only meaningful for `kind == "freq"`; range entries ignore it.
    #[serde(default)]
    pub band_search: bool,
}

impl ScanEntry {
    pub fn validate(&self) -> Result<(), String> {
        if self.kind != "freq" && self.kind != "range" {
            return Err("kind must be 'freq' or 'range'".into());
        }
        for (label, v) in [("freq", self.freq), ("start", self.start), ("end", self.end)] {
            if let Some(v) = v {
                if !(100_000..=9_000_000_000).contains(&v) {
                    return Err(format!("{label} out of range"));
                }
            }
        }
        if !(1_000..=5_000_000).contains(&self.step) {
            return Err("step out of range".into());
        }
        if !valid_mode(&self.mode) {
            return Err(format!("invalid mode: {}", self.mode));
        }
        if self.kind == "freq" {
            if self.freq.is_none() {
                return Err("freq is required for kind=freq".into());
            }
        } else {
            match (self.start, self.end) {
                (Some(s), Some(e)) => {
                    if e <= s {
                        return Err("end must be greater than start".into());
                    }
                }
                _ => return Err("start and end are required for kind=range".into()),
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ScanProfile {
    #[serde(default = "default_name")]
    pub name: String,
    #[serde(default)]
    pub entries: Vec<ScanEntry>,
    #[serde(default)]
    pub ignored_freqs: Vec<u64>,
    #[serde(default = "default_squelch")]
    pub squelch_db: f64,
    #[serde(default = "default_min_signal")]
    pub min_signal_ms: u64,
    #[serde(default = "default_hang")]
    pub hang_ms: u64,
    #[serde(default = "default_settle")]
    pub settle_ms: u64,
    #[serde(default = "default_measure")]
    pub measure_ms: u64,
    #[serde(default)]
    pub max_record_seconds: u64,
}

impl Default for ScanProfile {
    fn default() -> Self {
        Self {
            name: "default".into(),
            entries: Vec::new(),
            ignored_freqs: Vec::new(),
            squelch_db: 8.5,
            min_signal_ms: 400,
            hang_ms: 1200,
            settle_ms: 60,
            measure_ms: 80,
            max_record_seconds: 0,
        }
    }
}

impl ScanProfile {
    pub fn validate(&self) -> Result<(), String> {
        for e in &self.entries {
            e.validate()?;
        }
        if !(0.0..=60.0).contains(&self.squelch_db) {
            return Err("squelch_db out of range".into());
        }
        if self.min_signal_ms > 60_000 {
            return Err("min_signal_ms out of range".into());
        }
        if self.hang_ms > 60_000 {
            return Err("hang_ms out of range".into());
        }
        if self.settle_ms > 5_000 {
            return Err("settle_ms out of range".into());
        }
        if !(10..=5_000).contains(&self.measure_ms) {
            return Err("measure_ms out of range".into());
        }
        if self.max_record_seconds > 3_600 {
            return Err("max_record_seconds out of range".into());
        }
        Ok(())
    }

    pub fn from_value(v: &Value) -> Result<Self, String> {
        let mut p: ScanProfile = serde_json::from_value(v.clone()).map_err(|e| e.to_string())?;
        // `band_search` is only allowed for single-frequency entries; range
        // entries silently ignore it (normalised to false).
        for e in p.entries.iter_mut() {
            if e.kind != "freq" {
                e.band_search = false;
            }
        }
        p.validate()?;
        Ok(p)
    }

    pub fn to_json(&self) -> Value {
        serde_json::to_value(self).unwrap_or(Value::Null)
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SdrInfo {
    pub id: String,
    pub name: String,
    pub driver: String,
    #[serde(default)]
    pub min_freq: u64,
    #[serde(default)]
    pub max_freq: u64,
    #[serde(default)]
    pub sample_rate: u64,
    #[serde(default = "default_true")]
    pub connected: bool,
    #[serde(default)]
    pub tuner: String,
    #[serde(default = "default_max_rate")]
    pub max_sample_rate: u64,
    #[serde(default)]
    pub gain_db: Option<f64>,
}

fn default_max_rate() -> u64 {
    2_400_000
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct RecordingInfo {
    pub id: String,
    pub sdr: String,
    pub freq: u64,
    pub mode: String,
    pub name: Option<String>,
    pub started_at: DateTime<Utc>,
    pub ended_at: Option<DateTime<Utc>>,
    pub duration_ms: i64,
    pub peak_snr: Option<f64>,
    pub rssi: Option<f64>,
    pub codec: String,
    pub sample_rate: u32,
    pub channels: u32,
    pub size_bytes: u64,
    #[serde(skip)]
    pub path: String,
    pub wideband: bool,
}

impl RecordingInfo {
    pub fn public_value(&self) -> Value {
        let fmt = |d: &DateTime<Utc>| d.to_rfc3339_opts(SecondsFormat::Micros, true);
        json!({
            "id": self.id,
            "sdr": self.sdr,
            "freq": self.freq,
            "mode": self.mode,
            "name": self.name,
            "started_at": fmt(&self.started_at),
            "ended_at": self.ended_at.as_ref().map(fmt),
            "duration_ms": self.duration_ms,
            "peak_snr": self.peak_snr,
            "rssi": self.rssi,
            "codec": self.codec,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "size_bytes": self.size_bytes,
            "wideband": self.wideband,
        })
    }
}

pub fn new_id() -> String {
    use rand::RngCore;
    let mut bytes = [0u8; 8];
    rand::thread_rng().fill_bytes(&mut bytes);
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry_json(extra: Value) -> Value {
        let mut obj = json!({
            "kind": "freq",
            "freq": 145_500_000u64,
            "mode": "nfm",
            "name": "test",
            "enabled": true,
        });
        if let (Some(dst), Some(src)) = (obj.as_object_mut(), extra.as_object()) {
            for (k, v) in src {
                dst.insert(k.clone(), v.clone());
            }
        }
        obj
    }

    #[test]
    fn band_search_defaults_false_and_round_trips() {
        // Missing key -> false (backward compatible).
        let p = ScanProfile::from_value(&json!({
            "name": "legacy",
            "entries": [entry_json(json!({}))],
        }))
        .unwrap();
        assert!(!p.entries[0].band_search);
        // Serialization always includes the key.
        let out = p.to_json();
        assert_eq!(out["entries"][0]["band_search"], json!(false));

        // Explicit true round-trips through JSON text and back.
        let profile_json = json!({
            "name": "band",
            "entries": [
                entry_json(json!({"freq": 145_500_000u64, "band_search": true})),
                entry_json(json!({"freq": 433_500_000u64, "band_search": false})),
            ],
            "squelch_db": 9.5,
        });
        let parsed = ScanProfile::from_value(&profile_json).unwrap();
        assert!(parsed.entries[0].band_search);
        assert!(!parsed.entries[1].band_search);
        let serialized = serde_json::to_string(&parsed).unwrap();
        let reparsed = ScanProfile::from_value(&serde_json::from_str::<Value>(&serialized).unwrap()).unwrap();
        assert_eq!(reparsed.to_json(), parsed.to_json());
        assert_eq!(reparsed.to_json()["entries"][0]["band_search"], json!(true));
        assert_eq!(reparsed.to_json()["entries"][1]["band_search"], json!(false));
        assert!(reparsed.entries[0].band_search);
        assert!(!reparsed.entries[1].band_search);
    }

    #[test]
    fn band_search_is_ignored_for_range_entries() {
        let parsed = ScanProfile::from_value(&json!({
            "name": "range",
            "entries": [{
                "kind": "range",
                "start": 144_000_000u64,
                "end": 146_000_000u64,
                "step": 12_500,
                "mode": "nfm",
                "band_search": true,
            }],
        }))
        .expect("range entry with band_search must not be rejected");
        assert!(!parsed.entries[0].band_search);
        let encoded = parsed.to_json();
        assert_eq!(encoded["entries"][0]["band_search"], json!(false));
    }
}
