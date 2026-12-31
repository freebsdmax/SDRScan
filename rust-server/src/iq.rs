// SPDX-License-Identifier: GPL-3.0-or-later
//! Offline IQ file analysis + live IQ recordings (port of app/iq.py).
//!
//! IQ files uploaded from a client are stored under `DATA_DIR/iq` and opened
//! as on-demand recordings: every request reads only the needed slice.
//! Supported raw layouts are interleaved unsigned 8-bit (`cu8`), signed 16-bit
//! LE (`cs16`) and float32 LE (`cf32`), plus stereo WAV I/Q (PCM16 or float32)
//! whose rate is read from the WAV header.
//!
//! Demodulation covers the analog modes used by the native clients (AM, NFM,
//! WFM, USB, LSB) and the digital voice modes decoded through DSD-FME (P25,
//! DMR, NXDN, NXDN96). Output audio is always 16 kHz mono PCM16.
use crate::analysis;
use crate::decoder::{DsdFmeDecoder, GetFreqCallback, TuneCallback};
use base64::Engine as _;
use chrono::{DateTime, Local, Utc};
use num_complex::{Complex32, Complex64};
use rand::RngCore;
use rustfft::FftPlanner;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const SPECTRUM_LO_DB: f64 = -10.0;
pub const SPECTRUM_HI_DB: f64 = 30.0;
pub const SPECTRUM_SEGMENTS: usize = 8;
pub const LIVE_BLOCK_SECONDS: f64 = 0.068;
pub const DEFAULT_WATERFALL_AVG: i64 = 8;
pub const OUTPUT_SR: u32 = 16000;
pub const ANALOG_MODES: [&str; 5] = ["am", "nfm", "wfm", "usb", "lsb"];
pub const DIGITAL_MODES: [&str; 4] = ["p25", "dmr", "nxdn", "nxdn96"];
pub const IQ_MODES: [&str; 9] = [
    "am", "nfm", "wfm", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96",
];
pub const RAW_FORMATS: [&str; 3] = ["cu8", "cs16", "cf32"];
/// 2 GB test ceiling.
pub const MAX_UPLOAD_BYTES: u64 = 2 * 1024 * 1024 * 1024;
pub const MAX_SESSIONS: usize = 12;

pub fn default_bw(mode: &str) -> f64 {
    match mode {
        "am" => 9000.0,
        "nfm" => 12500.0,
        "wfm" => 200000.0,
        "usb" => 3000.0,
        "lsb" => 3000.0,
        "p25" => 12500.0,
        "dmr" => 12500.0,
        "nxdn" => 8000.0,
        "nxdn96" => 12500.0,
        _ => 12500.0,
    }
}

pub fn is_digital_mode(mode: &str) -> bool {
    DIGITAL_MODES.contains(&mode.trim().to_lowercase().as_str())
}

/// Error raised by the IQ layer. `NotFound` maps to HTTP 404 (Python
/// FileNotFoundError), `Invalid` maps to HTTP 400 (Python ValueError).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum IqError {
    NotFound(String),
    Invalid(String),
}

impl IqError {
    pub fn status_code(&self) -> u16 {
        match self {
            IqError::NotFound(_) => 404,
            IqError::Invalid(_) => 400,
        }
    }
    pub fn detail(&self) -> &str {
        match self {
            IqError::NotFound(s) | IqError::Invalid(s) => s,
        }
    }
    pub fn invalid(msg: impl Into<String>) -> Self {
        IqError::Invalid(msg.into())
    }
    pub fn not_found(msg: impl Into<String>) -> Self {
        IqError::NotFound(msg.into())
    }
}

impl std::fmt::Display for IqError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.detail())
    }
}

impl std::error::Error for IqError {}

// ---------------------------------------------------------------------------
// path / rand helpers
// ---------------------------------------------------------------------------
fn strip_verbatim(p: PathBuf) -> PathBuf {
    let s = p.to_string_lossy().to_string();
    if let Some(rest) = s.strip_prefix(r"\\?\") {
        if rest.len() >= 2 && rest.as_bytes()[1] == b':' {
            return PathBuf::from(rest);
        }
        if let Some(unc) = rest.strip_prefix("UNC\\") {
            return PathBuf::from(format!(r"\\{}", unc));
        }
    }
    p
}

fn expand_tilde(p: &Path) -> PathBuf {
    let s = p.to_string_lossy().to_string();
    if s == "~" || s.starts_with("~/") || s.starts_with("~\\") {
        let home = std::env::var("HOME")
            .ok()
            .or_else(|| std::env::var("USERPROFILE").ok())
            .unwrap_or_default();
        let rest = s.trim_start_matches('~').trim_start_matches(['/', '\\']);
        let mut out = PathBuf::from(home);
        if !rest.is_empty() {
            out.push(rest);
        }
        return out;
    }
    p.to_path_buf()
}

fn absolutize(p: &Path) -> PathBuf {
    let base = if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_default().join(p)
    };
    let mut out = PathBuf::new();
    for comp in base.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

/// Path.resolve(): absolute, `..` collapsed, symlinks resolved when possible.
fn resolve_path(p: &Path) -> PathBuf {
    let expanded = expand_tilde(p);
    match std::fs::canonicalize(&expanded) {
        Ok(c) => strip_verbatim(c),
        Err(_) => absolutize(&expanded),
    }
}

fn random_hex(bytes: usize) -> String {
    let mut buf = vec![0u8; bytes];
    rand::thread_rng().fill_bytes(&mut buf);
    let mut s = String::with_capacity(bytes * 2);
    for b in buf {
        use std::fmt::Write as _;
        let _ = write!(&mut s, "{:02x}", b);
    }
    s
}

fn read_up_to(f: &mut File, buf: &mut [u8]) -> std::io::Result<usize> {
    let mut total = 0usize;
    while total < buf.len() {
        let n = f.read(&mut buf[total..])?;
        if n == 0 {
            break;
        }
        total += n;
    }
    Ok(total)
}

fn py_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn py_val_to_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        Value::Bool(b) => {
            if *b {
                "True".into()
            } else {
                "False".into()
            }
        }
        other => other.to_string(),
    }
}

fn py_or_str(v: Option<&Value>, default: &str) -> String {
    match v {
        Some(val) if py_truthy(val) => py_val_to_string(val),
        _ => default.to_string(),
    }
}

fn py_or_f64(v: Option<&Value>, default: f64) -> f64 {
    match v {
        Some(val) if py_truthy(val) => match val {
            Value::Number(n) => n.as_f64().unwrap_or(default),
            Value::String(s) => s.trim().parse::<f64>().unwrap_or(default),
            Value::Bool(b) => {
                if *b {
                    1.0
                } else {
                    0.0
                }
            }
            _ => default,
        },
        _ => default,
    }
}

pub fn safe_name(name: &str) -> String {
    let base = if name.is_empty() { "capture.iq" } else { name };
    let leaf = path_leaf(base);
    let mut out = String::new();
    let mut in_run = false;
    for ch in leaf.chars() {
        let allowed = ch.is_ascii_alphanumeric() || ch == '.' || ch == '_' || ch == '-';
        if allowed {
            out.push(ch);
            in_run = false;
        } else if !in_run {
            out.push('_');
            in_run = true;
        }
    }
    let trimmed = out.trim_matches(|c| c == '.' || c == '_').to_string();
    let trimmed = if trimmed.is_empty() {
        "capture.iq".to_string()
    } else {
        trimmed
    };
    trimmed.chars().take(80).collect()
}

/// Emulates Windows `Path(name).name` (the server always runs on Windows).
fn path_leaf(name: &str) -> String {
    if name.is_empty() {
        return String::new();
    }
    let trimmed = name.trim_end_matches(['/', '\\']);
    if trimmed.is_empty() {
        return String::new();
    }
    let mut body = trimmed;
    let bytes = body.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' && bytes[0].is_ascii_alphabetic() {
        body = &body[2..];
        body = body.trim_start_matches(['/', '\\']);
        if body.is_empty() {
            return String::new();
        }
    }
    match body.rfind(['/', '\\']) {
        Some(i) => body[i + 1..].to_string(),
        None => body.to_string(),
    }
}

// ---------------------------------------------------------------------------
// analysis sessions (IqFile)
// ---------------------------------------------------------------------------
#[derive(Clone, Debug)]
pub struct IqFile {
    pub id: String,
    pub name: String,
    pub path: PathBuf,
    pub format: String,
    /// `u8` | `s16` | `f32`
    pub kind: String,
    pub sample_rate: f64,
    pub center_freq: f64,
    pub data_offset: u64,
    pub total_samples: u64,
    pub bytes_per_iq: u64,
    pub size_bytes: u64,
    pub persistent: bool,
    pub meta: Option<Value>,
}

impl IqFile {
    pub fn duration_s(&self) -> f64 {
        if self.sample_rate > 0.0 {
            self.total_samples as f64 / self.sample_rate
        } else {
            0.0
        }
    }

    pub fn to_json(&self) -> Value {
        let mut data = Map::new();
        data.insert("iq_id".into(), json!(self.id));
        data.insert("name".into(), json!(self.name));
        data.insert("format".into(), json!(self.format));
        data.insert("sample_rate".into(), json!(self.sample_rate));
        data.insert("center_freq".into(), json!(self.center_freq));
        data.insert("samples".into(), json!(self.total_samples));
        data.insert("duration_s".into(), json!(self.duration_s()));
        data.insert("size_bytes".into(), json!(self.size_bytes));
        data.insert("modes".into(), json!(IQ_MODES.to_vec()));
        if let Some(Value::Object(meta)) = &self.meta {
            // Older sidecars stored the old default `flatten: true`; only
            // honour the saved flag when the v2 marker is present, otherwise
            // show the recording as raw PSD like the live panorama.
            let flatten_v2 = meta
                .get("flatten_ver")
                .and_then(|v| v.as_u64())
                .unwrap_or(0)
                >= 2;
            for key in ["mode", "offset_hz", "bandwidth_hz", "fft", "avg", "flatten"] {
                if key == "flatten" {
                    let value = if flatten_v2 {
                        meta.get("flatten").and_then(|v| v.as_bool()).unwrap_or(false)
                    } else {
                        false
                    };
                    data.insert("flatten".into(), json!(value));
                    continue;
                }
                if let Some(v) = meta.get(key) {
                    if !v.is_null() {
                        data.insert(key.to_string(), v.clone());
                    }
                }
            }
        }
        Value::Object(data)
    }
}

fn session_store() -> &'static Mutex<Vec<(String, Arc<IqFile>)>> {
    static STORE: OnceLock<Mutex<Vec<(String, Arc<IqFile>)>>> = OnceLock::new();
    STORE.get_or_init(|| Mutex::new(Vec::new()))
}

fn store_session(token: String, sess: Arc<IqFile>) {
    let removed: Vec<Arc<IqFile>> = {
        let mut store = session_store().lock().unwrap_or_else(|e| e.into_inner());
        if let Some(slot) = store.iter_mut().find(|(k, _)| *k == token) {
            slot.1 = sess;
            return;
        }
        store.push((token, sess));
        if store.len() > MAX_SESSIONS {
            let excess = store.len() - MAX_SESSIONS;
            store.drain(0..excess).map(|(_, s)| s).collect()
        } else {
            Vec::new()
        }
    };
    for old in removed {
        if !old.persistent {
            let _ = std::fs::remove_file(&old.path);
        }
    }
}

pub fn get_session(iq_id: &str) -> Option<Arc<IqFile>> {
    let store = session_store().lock().unwrap_or_else(|e| e.into_inner());
    store
        .iter()
        .find(|(k, _)| k == iq_id)
        .map(|(_, s)| s.clone())
}

pub fn close_session(iq_id: &str) -> bool {
    let sess = {
        let mut store = session_store().lock().unwrap_or_else(|e| e.into_inner());
        match store.iter().position(|(k, _)| k == iq_id) {
            Some(idx) => Some(store.remove(idx).1),
            None => None,
        }
    };
    let Some(sess) = sess else { return false };
    if !sess.persistent {
        let _ = std::fs::remove_file(&sess.path);
    }
    true
}

#[cfg(test)]
pub(crate) fn reset_sessions_for_tests() {
    let drained: Vec<Arc<IqFile>> = {
        let mut store = session_store().lock().unwrap_or_else(|e| e.into_inner());
        store.drain(..).map(|(_, s)| s).collect()
    };
    for s in drained {
        if !s.persistent {
            let _ = std::fs::remove_file(&s.path);
        }
    }
}

pub fn _iq_dir(base_dir: &Path) -> PathBuf {
    let path = base_dir.join("iq");
    let _ = std::fs::create_dir_all(&path);
    path
}

pub fn new_upload_path(base_dir: &Path, name: &str) -> (String, PathBuf) {
    let token = random_hex(8);
    let path = _iq_dir(base_dir).join(format!("{}_{}", token, safe_name(name)));
    (token, path)
}

// ---------------------------------------------------------------------------
// WAV probe + upload registration
// ---------------------------------------------------------------------------
/// Probe a stereo I/Q WAV file: returns (kind, sample_rate, data_offset, data_bytes).
fn probe_wav(path: &Path) -> Result<(String, u64, u64, u64), IqError> {
    let size = std::fs::metadata(path)
        .map_err(|e| IqError::invalid(e.to_string()))?
        .len();
    let mut fh = File::open(path).map_err(|e| IqError::invalid(e.to_string()))?;
    let mut head = [0u8; 12];
    let n = read_up_to(&mut fh, &mut head).map_err(|e| IqError::invalid(e.to_string()))?;
    if n < 12 || &head[0..4] != b"RIFF" || &head[8..12] != b"WAVE" {
        return Err(IqError::invalid("це не WAV-файл"));
    }
    let mut pos: u64 = 12;
    let mut fmt: Option<(u16, u16, u32, u16)> = None;
    let mut data_offset: i64 = -1;
    let mut data_size: u64 = 0;
    while pos + 8 <= size {
        fh.seek(SeekFrom::Start(pos))
            .map_err(|e| IqError::invalid(e.to_string()))?;
        let mut chunk = [0u8; 8];
        let n = read_up_to(&mut fh, &mut chunk).map_err(|e| IqError::invalid(e.to_string()))?;
        if n < 8 {
            break;
        }
        let cid = &chunk[0..4];
        let csize = u32::from_le_bytes([chunk[4], chunk[5], chunk[6], chunk[7]]) as u64;
        let payload = pos + 8;
        if cid == b"fmt " {
            let want = csize.min(40) as usize;
            let mut body = vec![0u8; want];
            let n = read_up_to(&mut fh, &mut body).map_err(|e| IqError::invalid(e.to_string()))?;
            body.truncate(n);
            if body.len() >= 16 {
                let audio_fmt = u16::from_le_bytes([body[0], body[1]]);
                let channels = u16::from_le_bytes([body[2], body[3]]);
                let rate = u32::from_le_bytes([body[4], body[5], body[6], body[7]]);
                let bits = u16::from_le_bytes([body[14], body[15]]);
                fmt = Some((audio_fmt, channels, rate, bits));
            }
        } else if cid == b"data" {
            data_offset = payload as i64;
            data_size = csize;
            if csize == 0 || csize == 0xFFFF_FFFF || payload.saturating_add(csize) > size {
                data_size = size - payload;
            }
            break;
        }
        if csize == 0 {
            break;
        }
        pos = payload + csize + (csize & 1);
    }
    let Some((audio_fmt, channels, rate, bits)) = fmt else {
        return Err(IqError::invalid("у WAV немає секцій fmt/data"));
    };
    if data_offset < 0 {
        return Err(IqError::invalid("у WAV немає секцій fmt/data"));
    }
    if channels != 2 {
        return Err(IqError::invalid("для IQ потрібен стерео WAV (2 канали I/Q)"));
    }
    if !(8000..=100_000_000).contains(&rate) {
        return Err(IqError::invalid(format!(
            "некоректна частота дискретизації WAV: {rate}"
        )));
    }
    let (kind, bytes_per_iq): (&str, u64) = if audio_fmt == 1 && bits == 16 {
        ("s16", 4)
    } else if audio_fmt == 3 && bits == 32 {
        ("f32", 8)
    } else {
        return Err(IqError::invalid("WAV IQ підтримує PCM16 або float32 stereo"));
    };
    data_size -= data_size % bytes_per_iq;
    Ok((kind.to_string(), rate as u64, data_offset as u64, data_size))
}

pub fn register_upload(
    token: &str,
    path: &Path,
    name: &str,
    fmt: &str,
    sample_rate: i64,
    center_freq: f64,
) -> Result<Arc<IqFile>, IqError> {
    let trimmed = fmt.trim().to_lowercase();
    let mut norm_fmt = trimmed.clone();
    if trimmed.is_empty() || trimmed == "auto" {
        let ext = path
            .extension()
            .map(|e| format!(".{}", e.to_string_lossy().to_lowercase()))
            .unwrap_or_default();
        norm_fmt = match ext.as_str() {
            ".wav" => "wav_iq".to_string(),
            ".cu8" | ".u8" => "cu8".to_string(),
            ".cs16" | ".c16" => "cs16".to_string(),
            ".cf32" | ".c32" => "cf32".to_string(),
            _ => "cu8".to_string(),
        };
    }
    if norm_fmt == "wav" {
        norm_fmt = "wav_iq".to_string();
    }
    if !(RAW_FORMATS.contains(&norm_fmt.as_str()) || norm_fmt == "wav_iq") {
        return Err(IqError::invalid(format!("невідомий формат IQ: {norm_fmt}")));
    }
    let size = std::fs::metadata(path)
        .map_err(|e| IqError::invalid(e.to_string()))?
        .len();
    if size == 0 {
        return Err(IqError::invalid("порожній IQ-файл"));
    }
    let kind: String;
    let rate: u64;
    let data_offset: u64;
    let data_bytes: u64;
    let bytes_per_iq: u64;
    if norm_fmt == "wav_iq" {
        let (k, r, off, bytes) = probe_wav(path)?;
        bytes_per_iq = if k == "s16" { 4 } else { 8 };
        kind = k;
        rate = r;
        data_offset = off;
        data_bytes = bytes;
    } else {
        if !(8000..=100_000_000).contains(&sample_rate) {
            return Err(IqError::invalid(
                "частота дискретизації має бути 8 кГц…100 МГц",
            ));
        }
        rate = sample_rate as u64;
        kind = match norm_fmt.as_str() {
            "cu8" => "u8".to_string(),
            "cs16" => "s16".to_string(),
            _ => "f32".to_string(),
        };
        bytes_per_iq = match kind.as_str() {
            "u8" => 2,
            "s16" => 4,
            _ => 8,
        };
        data_offset = 0;
        data_bytes = size - (size % bytes_per_iq);
    }
    let samples = data_bytes / bytes_per_iq;
    if samples < 16 {
        return Err(IqError::invalid("замало IQ-семплів для аналізу"));
    }
    let center_freq = if center_freq.is_finite() && (0.0..=100e9).contains(&center_freq) {
        center_freq
    } else {
        0.0
    };
    let sess = Arc::new(IqFile {
        id: token.to_string(),
        name: safe_name(name),
        path: path.to_path_buf(),
        format: norm_fmt,
        kind,
        sample_rate: rate as f64,
        center_freq,
        data_offset,
        total_samples: samples,
        bytes_per_iq,
        size_bytes: size,
        persistent: false,
        meta: None,
    });
    store_session(token.to_string(), sess.clone());
    Ok(sess)
}

// ---------------------------------------------------------------------------
// Live IQ recordings (raw cu8 from the receiver stream)
// ---------------------------------------------------------------------------
pub fn recordings_dir(base_dir: &Path, directory: Option<&Path>) -> PathBuf {
    let path = match directory {
        Some(d) if !d.to_string_lossy().trim().is_empty() => resolve_path(d),
        _ => base_dir.join("iq_recordings"),
    };
    let _ = std::fs::create_dir_all(&path);
    path
}

/// Filename-friendly frequency range captured by a raw IQ recording.
fn freq_range_label(center_freq: f64, sample_rate: f64) -> String {
    if center_freq <= 0.0 || !center_freq.is_finite() {
        return "0MHz".to_string();
    }
    if sample_rate > 0.0 && sample_rate.is_finite() {
        let low = (center_freq - sample_rate / 2.0).max(0.0) / 1e6;
        let high = (center_freq + sample_rate / 2.0) / 1e6;
        format!("{low:.4}-{high:.4}MHz")
    } else {
        format!("{:.4}MHz", center_freq / 1e6)
    }
}

/// Optional settings for [`IqRecorder::new`] (mirrors the Python keyword args).
#[derive(Clone, Debug)]
pub struct IqRecorderOptions<'a> {
    pub mode: &'a str,
    pub offset_hz: f64,
    pub bandwidth_hz: f64,
    pub fft: i64,
    pub avg: i64,
    pub flatten: bool,
    pub directory: Option<&'a Path>,
    pub device_id: Option<&'a str>,
    pub device_name: Option<&'a str>,
}

impl Default for IqRecorderOptions<'_> {
    fn default() -> Self {
        Self {
            mode: "nfm",
            offset_hz: 0.0,
            bandwidth_hz: 0.0,
            fft: 1024,
            avg: DEFAULT_WATERFALL_AVG,
            flatten: false,
            directory: None,
            device_id: None,
            device_name: None,
        }
    }
}

/// Writes incoming raw cu8 IQ blocks to a persistent recording.
pub struct IqRecorder {
    pub base_dir: PathBuf,
    pub dir: PathBuf,
    pub sample_rate: f64,
    pub center_freq: f64,
    pub device_id: String,
    pub device_name: String,
    pub mode: String,
    pub offset_hz: f64,
    pub bandwidth_hz: f64,
    pub fft: i64,
    pub avg: i64,
    pub flatten: bool,
    pub started_at: DateTime<Utc>,
    pub rec_id: String,
    pub path: PathBuf,
    pub meta_path: PathBuf,
    file: Option<File>,
    pub samples: u64,
    pub bytes_written: u64,
    closed: bool,
    error: Option<String>,
}

impl IqRecorder {
    pub fn new(
        base_dir: &Path,
        sample_rate: f64,
        center_freq: f64,
        opts: IqRecorderOptions<'_>,
    ) -> Result<Self, IqError> {
        if sample_rate <= 0.0 {
            return Err(IqError::invalid(
                "некоректна частота дискретизації для запису IQ",
            ));
        }
        let dir = recordings_dir(base_dir, opts.directory);
        let center_freq = if center_freq == 0.0 { 0.0 } else { center_freq };
        let mode = opts.mode.to_string();
        let offset_hz = if opts.offset_hz == 0.0 { 0.0 } else { opts.offset_hz };
        let bandwidth_hz = if opts.bandwidth_hz == 0.0 { 0.0 } else { opts.bandwidth_hz };
        let fft = if opts.fft == 0 { 1024 } else { opts.fft };
        let raw_avg = if opts.avg == 0 { DEFAULT_WATERFALL_AVG } else { opts.avg };
        let avg = raw_avg.clamp(1, 16);
        let flatten = opts.flatten;

        let started_at = Utc::now();
        let local = started_at.with_timezone(&Local);
        let stamp = local.format("%Y-%m-%d_%H-%M-%S").to_string();
        let band = freq_range_label(center_freq, sample_rate);
        let stem = format!("{stamp}_{band}");
        let mut rec_id = stem.clone();
        let mut candidate = dir.join(format!("{stem}.cu8"));
        if candidate.exists() {
            rec_id = format!("{stem}_{}", random_hex(3));
            candidate = dir.join(format!("{rec_id}.cu8"));
        }
        let path = candidate;
        let meta_path = dir.join(format!("{rec_id}.json"));
        let file = File::create(&path).map_err(|e| IqError::invalid(e.to_string()))?;
        Ok(Self {
            base_dir: base_dir.to_path_buf(),
            dir,
            sample_rate,
            center_freq,
            device_id: opts.device_id.unwrap_or("").to_string(),
            device_name: opts.device_name.unwrap_or("").to_string(),
            mode,
            offset_hz,
            bandwidth_hz,
            fft,
            avg,
            flatten,
            started_at,
            rec_id,
            path,
            meta_path,
            file: Some(file),
            samples: 0,
            bytes_written: 0,
            closed: false,
            error: None,
        })
    }

    pub fn duration_s(&self) -> f64 {
        if self.sample_rate > 0.0 {
            self.samples as f64 / self.sample_rate
        } else {
            0.0
        }
    }

    pub fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    pub fn is_closed(&self) -> bool {
        self.closed
    }

    fn file_name(&self) -> String {
        self.path
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default()
    }

    pub fn status(&self) -> Value {
        let name = self.file_name();
        let low_hz = if self.center_freq > 0.0 {
            (self.center_freq - self.sample_rate / 2.0).max(0.0)
        } else {
            0.0
        };
        let high_hz = if self.center_freq > 0.0 {
            self.center_freq + self.sample_rate / 2.0
        } else {
            0.0
        };
        json!({
            "id": self.rec_id,
            "name": name,
            "file": name,
            "format": "cu8",
            "sample_rate": self.sample_rate,
            "center_freq": self.center_freq,
            "freq_low_hz": low_hz,
            "freq_high_hz": high_hz,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "mode": self.mode,
            "offset_hz": self.offset_hz,
            "bandwidth_hz": self.bandwidth_hz,
            "fft": self.fft,
            "avg": self.avg,
            "flatten": self.flatten,
            "flatten_ver": 2,
            "samples": self.samples,
            "duration_s": self.duration_s(),
            "size_bytes": self.bytes_written,
            "created_at": self
                .started_at
                .to_rfc3339_opts(chrono::SecondsFormat::Micros, false),
        })
    }

    pub fn write(&mut self, data: &[u8]) {
        if self.closed || data.is_empty() || self.error.is_some() {
            return;
        }
        let usable = data.len() - (data.len() & 1);
        if usable == 0 {
            return;
        }
        let result = match self.file.as_mut() {
            Some(fh) => fh.write_all(&data[..usable]),
            None => return,
        };
        match result {
            Ok(()) => {
                self.bytes_written += usable as u64;
                self.samples += (usable / 2) as u64;
            }
            Err(e) => self.error = Some(e.to_string()),
        }
    }

    /// Closes the recording; returns metadata (or None when nothing usable was
    /// written). Persists the JSON sidecar and a `.tmp` atomic replace.
    pub fn stop(&mut self) -> Option<Value> {
        if self.closed {
            return None;
        }
        self.closed = true;
        if let Some(mut fh) = self.file.take() {
            if let Err(e) = fh.flush() {
                if self.error.is_none() {
                    self.error = Some(e.to_string());
                }
            }
            drop(fh);
        }
        if self.bytes_written < 32 || self.error.is_some() {
            let _ = std::fs::remove_file(&self.path);
            return None;
        }
        let meta = self.status();
        let text = match serde_json::to_string_pretty(&meta) {
            Ok(t) => format!("{t}\n"),
            Err(_) => String::new(),
        };
        if !text.is_empty() {
            let tmp = self.meta_path.with_extension("json.tmp");
            if std::fs::write(&tmp, text.as_bytes()).is_ok() {
                if std::fs::rename(&tmp, &self.meta_path).is_err() {
                    let _ = std::fs::remove_file(&self.meta_path);
                    if std::fs::rename(&tmp, &self.meta_path).is_err() {
                        let _ = std::fs::remove_file(&tmp);
                    }
                }
            }
        }
        Some(meta)
    }
}

fn safe_rec_id(rec_id: &str) -> Result<String, IqError> {
    let rid = rec_id.trim();
    let valid = !rid.is_empty()
        && rid.len() <= 120
        && rid
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'_' || b == b'-');
    if !valid {
        return Err(IqError::invalid("некоректний id IQ-запису"));
    }
    Ok(rid.to_string())
}

pub fn list_recordings(base_dir: &Path, directory: Option<&Path>) -> Vec<Value> {
    let folder = recordings_dir(base_dir, directory);
    let mut items: Vec<(String, Value)> = Vec::new();
    let Ok(entries) = std::fs::read_dir(&folder) else {
        return Vec::new();
    };
    for entry in entries.flatten() {
        let meta_path = entry.path();
        let fname = meta_path
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if !fname.ends_with(".json") || !meta_path.is_file() {
            continue;
        }
        let Ok(text) = std::fs::read_to_string(&meta_path) else {
            continue;
        };
        let Ok(Value::Object(mut meta)) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        let file_name = py_or_str(meta.get("file"), "");
        if file_name.is_empty() {
            continue;
        }
        let path = folder.join(&file_name);
        if !path.is_file() {
            continue;
        }
        let Ok(stat) = std::fs::metadata(&path) else {
            continue;
        };
        let size = stat.len();
        let sample_rate = py_or_f64(meta.get("sample_rate"), 0.0);
        let samples = size / 2;
        let stem = meta_path
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        let id = py_or_str(meta.get("id"), &stem);
        let name = py_or_str(meta.get("name"), &path.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default());
        meta.insert("id".into(), json!(id));
        meta.insert("name".into(), json!(name));
        meta.insert("format".into(), json!("cu8"));
        meta.insert("samples".into(), json!(samples));
        meta.insert("size_bytes".into(), json!(size));
        let duration = if sample_rate > 0.0 {
            samples as f64 / sample_rate
        } else {
            0.0
        };
        meta.insert("duration_s".into(), json!(duration));
        let sort_key = match meta.get("created_at") {
            Some(v) if py_truthy(v) => py_val_to_string(v),
            _ => match meta.get("id") {
                Some(v) if py_truthy(v) => py_val_to_string(v),
                _ => String::new(),
            },
        };
        items.push((sort_key, Value::Object(meta)));
    }
    items.sort_by(|a, b| b.0.cmp(&a.0));
    items.into_iter().map(|(_, v)| v).collect()
}

fn is_strictly_inside(folder: &Path, path: &Path) -> bool {
    let folder_res = resolve_path(folder);
    let path_res = resolve_path(path);
    path_res.ancestors().skip(1).any(|p| p == folder_res)
}

pub struct RecordingImportTarget {
    pub id: String,
    pub file_name: String,
    pub final_path: PathBuf,
    pub tmp_path: PathBuf,
    pub meta_path: PathBuf,
}

/// Choose a safe unique id/filename inside the server IQ-recordings folder for
/// a client-side recording that is being uploaded (explicit sync client->server).
pub fn prepare_recording_import(
    base_dir: &Path,
    directory: Option<&Path>,
    requested_name: &str,
    requested_id: &str,
) -> Result<RecordingImportTarget, IqError> {
    let folder = recordings_dir(base_dir, directory);
    std::fs::create_dir_all(&folder)
        .map_err(|e| IqError::invalid(format!("cannot create IQ recordings dir: {e}")))?;
    let leaf = requested_name
        .trim()
        .replace('\\', "/")
        .rsplit('/')
        .next()
        .unwrap_or("")
        .trim()
        .to_string();
    let mut file_name: String = leaf
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '_'
            }
        })
        .collect();
    if file_name.is_empty() || file_name == "." || file_name == ".." {
        file_name = "recording.cu8".to_string();
    }
    if file_name.len() > 180 {
        file_name.truncate(180);
    }
    let (stem, ext) = match file_name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() && !e.is_empty() => (s.to_string(), format!(".{e}")),
        _ => (file_name.clone(), String::new()),
    };
    let mut id_seed: String = requested_id
        .trim()
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '_'
            }
        })
        .collect();
    if id_seed.is_empty() {
        id_seed = stem
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
                    c
                } else {
                    '_'
                }
            })
            .collect();
    }
    if id_seed.trim_matches(['.', '_', '-']).is_empty() {
        id_seed = random_hex(8);
    }
    if id_seed.len() > 110 {
        id_seed.truncate(110);
    }
    let mut id = id_seed.clone();
    let mut n = 2;
    while folder.join(format!("{id}.json")).exists() {
        id = format!("{id_seed}-{n}");
        n += 1;
        if n > 10_000 {
            return Err(IqError::invalid("cannot allocate IQ recording id"));
        }
    }
    let mut final_name = file_name.clone();
    let mut m = 2;
    while folder.join(&final_name).exists() {
        final_name = format!("{stem}_{m}{ext}");
        m += 1;
        if m > 10_000 {
            return Err(IqError::invalid("cannot allocate IQ recording filename"));
        }
    }
    let final_path = folder.join(&final_name);
    let tmp_path = folder.join(format!(".{final_name}.part"));
    let meta_path = folder.join(format!("{id}.json"));
    Ok(RecordingImportTarget {
        id,
        file_name: final_name,
        final_path,
        tmp_path,
        meta_path,
    })
}

/// Resolve the raw IQ file path of a saved recording (for explicit download).
pub fn recording_file_path(
    base_dir: &Path,
    rec_id: &str,
    directory: Option<&Path>,
) -> Result<PathBuf, IqError> {
    let folder = recordings_dir(base_dir, directory);
    let rid = safe_rec_id(rec_id)?;
    let meta_path = folder.join(format!("{rid}.json"));
    if !meta_path.is_file() {
        return Err(IqError::not_found("IQ-запис не знайдено"));
    }
    let text = std::fs::read_to_string(&meta_path)
        .map_err(|_| IqError::invalid("не вдалося прочитати IQ-запис"))?;
    let Ok(Value::Object(meta)) = serde_json::from_str::<Value>(&text) else {
        return Err(IqError::invalid("некоректний заголовок IQ-запису"));
    };
    let file_name = py_or_str(meta.get("file"), "");
    let path = folder.join(&file_name);
    if file_name.is_empty() || !is_strictly_inside(&folder, &path) || !path.is_file() {
        return Err(IqError::not_found("файл IQ-запису відсутній"));
    }
    Ok(path)
}

pub fn open_recording(
    base_dir: &Path,
    rec_id: &str,
    directory: Option<&Path>,
) -> Result<Arc<IqFile>, IqError> {
    let folder = recordings_dir(base_dir, directory);
    let rid = safe_rec_id(rec_id)?;
    let meta_path = folder.join(format!("{rid}.json"));
    if !meta_path.is_file() {
        return Err(IqError::not_found("IQ-запис не знайдено"));
    }
    let text = std::fs::read_to_string(&meta_path)
        .map_err(|_| IqError::invalid("пошкоджені метадані IQ-запису"))?;
    let Ok(Value::Object(meta_obj)) = serde_json::from_str::<Value>(&text) else {
        return Err(IqError::invalid("пошкоджені метадані IQ-запису"));
    };
    let meta = Value::Object(meta_obj);
    let file_name = py_or_str(meta.get("file"), "");
    let path = folder.join(&file_name);
    if file_name.is_empty() || !is_strictly_inside(&folder, &path) || !path.is_file() {
        return Err(IqError::not_found("файл IQ-запису відсутній"));
    }
    let sample_rate = py_or_f64(meta.get("sample_rate"), 0.0);
    if sample_rate < 8000.0 {
        return Err(IqError::invalid(
            "некоректна частота дискретизації IQ-запису",
        ));
    }
    let size = std::fs::metadata(&path)
        .map_err(|_| IqError::not_found("файл IQ-запису відсутній"))?
        .len();
    let samples = size / 2;
    if samples < 16 {
        return Err(IqError::invalid("IQ-запис порожній"));
    }
    let token = random_hex(8);
    let path_resolved = resolve_path(&path);
    let name = py_or_str(
        meta.get("name"),
        &path
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default(),
    );
    let sess = Arc::new(IqFile {
        id: token.clone(),
        name,
        path: path_resolved,
        format: "cu8".into(),
        kind: "u8".into(),
        sample_rate,
        center_freq: py_or_f64(meta.get("center_freq"), 0.0),
        data_offset: 0,
        total_samples: samples,
        bytes_per_iq: 2,
        size_bytes: size,
        persistent: true,
        meta: Some(meta),
    });
    store_session(token, sess.clone());
    Ok(sess)
}

pub fn delete_recording(
    base_dir: &Path,
    rec_id: &str,
    directory: Option<&Path>,
) -> Result<bool, IqError> {
    let folder = recordings_dir(base_dir, directory);
    let rid = safe_rec_id(rec_id)?;
    let meta_path = folder.join(format!("{rid}.json"));
    if !meta_path.is_file() {
        return Ok(false);
    }
    let meta_res = std::fs::read_to_string(&meta_path)
        .ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok());
    if let Some(Value::Object(meta)) = meta_res {
        let file_name = py_or_str(meta.get("file"), "");
        if !file_name.is_empty() {
            let path = folder.join(&file_name);
            if is_strictly_inside(&folder, &path) {
                let _ = std::fs::remove_file(&path);
            }
        }
    }
    let _ = std::fs::remove_file(&meta_path);
    Ok(true)
}

// ---------------------------------------------------------------------------
// IQ file access
// ---------------------------------------------------------------------------
pub fn read_iq(sess: &IqFile, start: i64, count: i64) -> Vec<Complex32> {
    let total = sess.total_samples as i64;
    let start = start.max(0).min(total);
    let count = count.max(0).min(total - start);
    if count <= 0 {
        return Vec::new();
    }
    let offset = sess.data_offset + (start as u64) * sess.bytes_per_iq;
    let want = count as usize * sess.bytes_per_iq as usize;
    let buf = (|| -> std::io::Result<Vec<u8>> {
        let mut fh = File::open(&sess.path)?;
        fh.seek(SeekFrom::Start(offset))?;
        let mut buf = vec![0u8; want];
        let mut got = 0usize;
        while got < want {
            let n = fh.read(&mut buf[got..])?;
            if n == 0 {
                break;
            }
            got += n;
        }
        buf.truncate(got);
        Ok(buf)
    })();
    let buf = match buf {
        Ok(b) => b,
        Err(e) => {
            eprintln!("[iq] cannot read {}: {e}", sess.path.display());
            return Vec::new();
        }
    };
    match sess.kind.as_str() {
        "u8" => {
            let n = buf.len() / 2;
            let mut out = Vec::with_capacity(n);
            for k in 0..n {
                let i = (buf[2 * k] as f32 - 127.5) / 127.5;
                let q = (buf[2 * k + 1] as f32 - 127.5) / 127.5;
                out.push(Complex32::new(i, q));
            }
            out
        }
        "s16" => {
            let n = buf.len() / 4;
            let mut out = Vec::with_capacity(n);
            for k in 0..n {
                let i = i16::from_le_bytes([buf[4 * k], buf[4 * k + 1]]) as f32 / 32768.0;
                let q = i16::from_le_bytes([buf[4 * k + 2], buf[4 * k + 3]]) as f32 / 32768.0;
                out.push(Complex32::new(i, q));
            }
            out
        }
        _ => {
            let n = buf.len() / 8;
            let mut out = Vec::with_capacity(n);
            for k in 0..n {
                let mut i = f32::from_le_bytes([
                    buf[8 * k],
                    buf[8 * k + 1],
                    buf[8 * k + 2],
                    buf[8 * k + 3],
                ]);
                let mut q = f32::from_le_bytes([
                    buf[8 * k + 4],
                    buf[8 * k + 5],
                    buf[8 * k + 6],
                    buf[8 * k + 7],
                ]);
                if !i.is_finite() {
                    i = 0.0;
                }
                if !q.is_finite() {
                    q = 0.0;
                }
                out.push(Complex32::new(i, q));
            }
            out
        }
    }
}

fn power_of_two(value: i64, low: usize, high: usize) -> usize {
    let v = value.clamp(low as i64, high as i64) as f64;
    let exp = v.log2().round_ties_even() as i32;
    1usize << exp.max(0)
}

fn hann_f32(n: usize) -> Vec<f32> {
    if n <= 1 {
        return vec![1.0; n.max(1)];
    }
    let step = 2.0 * std::f64::consts::PI / (n as f64 - 1.0);
    (0..n)
        .map(|i| {
            let w = i as f64 * step;
            (0.5 - 0.5 * w.cos()) as f32
        })
        .collect()
}

fn rolling_min(values: &[f64], window: usize) -> Vec<f64> {
    if window <= 1 {
        return values.to_vec();
    }
    let n = values.len();
    let pad = (window / 2) as i64;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let mut m = f64::INFINITY;
        for k in 0..window as i64 {
            let idx = i as i64 + k - pad;
            let v = if idx < 0 {
                values[0]
            } else if idx >= n as i64 {
                values[n - 1]
            } else {
                values[idx as usize]
            };
            if v < m {
                m = v;
            }
        }
        out.push(m);
    }
    out
}

fn rolling_max(values: &[f64], window: usize) -> Vec<f64> {
    if window <= 1 {
        return values.to_vec();
    }
    let n = values.len();
    let pad = (window / 2) as i64;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let mut m = f64::NEG_INFINITY;
        for k in 0..window as i64 {
            let idx = i as i64 + k - pad;
            let v = if idx < 0 {
                values[0]
            } else if idx >= n as i64 {
                values[n - 1]
            } else {
                values[idx as usize]
            };
            if v > m {
                m = v;
            }
        }
        out.push(m);
    }
    out
}

fn flatten_baseline(db: &[f64]) -> Vec<f64> {
    let n = db.len();
    if n < 8 {
        return db.to_vec();
    }
    let mut window = std::cmp::max(5, (n / 8) | 1);
    let limit = if n % 2 == 1 { n } else { n - 1 };
    window = std::cmp::min(window, limit);
    if window < 3 {
        return db.to_vec();
    }
    let low = rolling_min(db, window);
    rolling_max(&low, window)
}

fn relative_db(db: &[f64], flatten: bool) -> Vec<f64> {
    let rel: Vec<f64> = if flatten {
        let base = flatten_baseline(db);
        db.iter().zip(base.iter()).map(|(a, b)| a - b).collect()
    } else {
        let med = analysis::median(db);
        db.iter().map(|a| a - med).collect()
    };
    let med = analysis::median(&rel);
    rel.iter().map(|v| v - med).collect()
}

fn live_block_params(sess: &IqFile, n: usize) -> (f64, i64, usize) {
    let sr = sess.sample_rate;
    let block_samples = ((sr * LIVE_BLOCK_SECONDS).round_ties_even() as i64).max(1);
    let segments = if block_samples >= n as i64 {
        std::cmp::min(SPECTRUM_SEGMENTS, (block_samples / n as i64).max(1) as usize)
    } else {
        1
    };
    (sr, block_samples, segments)
}

fn welch_psd(
    sess: &IqFile,
    start: i64,
    n: usize,
    segments: usize,
    window: &[f32],
    coherent_gain: f64,
) -> Option<Vec<f64>> {
    let total = n * segments;
    let mut iq = read_iq(sess, start, total as i64);
    if iq.is_empty() {
        return None;
    }
    if iq.len() < total {
        iq.resize(total, Complex32::new(0.0, 0.0));
    }
    let denom_f32 = ((n as f64) * coherent_gain.max(1e-9)) as f32;
    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(n);
    let half = n / 2;
    let mut sum = vec![0.0f32; n];
    for s in 0..segments {
        let base = s * n;
        let mut buf: Vec<Complex32> = (0..n)
            .map(|i| {
                let c = iq[base + i];
                let w = window[i];
                Complex32::new(c.re * w, c.im * w)
            })
            .collect();
        fft.process(&mut buf);
        for j in 0..n {
            let v = buf[(j + half) % n];
            let amp = v.norm() / denom_f32;
            sum[j] += amp * amp;
        }
    }
    let seg_f32 = segments as f32;
    Some(sum.iter().map(|&v| (v / seg_f32) as f64).collect())
}

fn quantize(rel: &[f64]) -> Vec<u8> {
    let span = SPECTRUM_HI_DB - SPECTRUM_LO_DB;
    rel.iter()
        .map(|&v| {
            let scale = ((v - SPECTRUM_LO_DB) / span).clamp(0.0, 1.0);
            (scale * 255.0).round_ties_even() as u8
        })
        .collect()
}

pub fn spectrum_frame(
    sess: &IqFile,
    time_s: f64,
    fft: i64,
    avg: i64,
    flatten: bool,
) -> Result<Value, IqError> {
    let n = power_of_two(fft, 128, 8192);
    let (sr, block_samples, segments) = live_block_params(sess, n);
    let window = hann_f32(n);
    let coherent_gain = {
        let mean = window.iter().map(|&v| v as f64).sum::<f64>() / n as f64;
        if mean != 0.0 {
            mean
        } else {
            0.5
        }
    };
    let avg = {
        let a = if avg == 0 { 1 } else { avg };
        a.clamp(1, 16)
    };
    let total_blocks = std::cmp::max(
        1,
        ((sess.total_samples as f64) / (block_samples as f64)).ceil() as i64,
    );
    let t = if time_s.is_nan() { 0.0 } else { time_s.max(0.0) };
    let mut frame = (t * sr / block_samples as f64).floor() as i64;
    frame = frame.clamp(0, total_blocks - 1);
    let first = std::cmp::max(0, frame - avg + 1);
    let mut psd = vec![0.0f64; n];
    let mut used = 0i64;
    for idx in first..=frame {
        if let Some(current) = welch_psd(
            sess,
            idx * block_samples,
            n,
            segments,
            &window,
            coherent_gain,
        ) {
            for (p, c) in psd.iter_mut().zip(current.iter()) {
                *p += *c;
            }
            used += 1;
        }
    }
    if used == 0 {
        return Err(IqError::invalid("файл не містить даних"));
    }
    let used_f = used as f64;
    for p in &mut psd {
        *p /= used_f;
    }
    let db: Vec<f64> = psd.iter().map(|&p| 10.0 * (p + 1e-15).log10()).collect();
    let noise_db = analysis::median(&db);
    let rel = relative_db(&db, flatten);
    let data = quantize(&rel);
    let mut peak_idx = 0usize;
    let mut peak_val = f64::NEG_INFINITY;
    for (i, &v) in rel.iter().enumerate() {
        if v > peak_val {
            peak_val = v;
            peak_idx = i;
        }
    }
    let bin_hz = sr / n as f64;
    let peak_offset = (peak_idx as f64 - n as f64 / 2.0 + 0.5) * bin_hz;
    let b64 = base64::engine::general_purpose::STANDARD.encode(&data);
    Ok(json!({
        "iq_id": sess.id,
        "time": time_s,
        "fft": n,
        "sample_rate": sr,
        "span_hz": sr,
        "center_freq": sess.center_freq,
        "lo": SPECTRUM_LO_DB,
        "hi": SPECTRUM_HI_DB,
        "noise_db": noise_db,
        "peak_db": peak_val,
        "peak_offset_hz": peak_offset,
        "data": b64,
    }))
}

pub fn waterfall_frame(
    sess: &IqFile,
    rows: i64,
    fft: i64,
    avg: i64,
    flatten: bool,
) -> Result<Value, IqError> {
    let rows = rows.clamp(16, 256) as usize;
    let n = power_of_two(fft, 256, 2048);
    let (sr, block_samples, segments) = live_block_params(sess, n);
    let window = hann_f32(n);
    let coherent_gain = {
        let mean = window.iter().map(|&v| v as f64).sum::<f64>() / n as f64;
        if mean != 0.0 {
            mean
        } else {
            0.5
        }
    };
    let avg = {
        let a = if avg == 0 { 1 } else { avg };
        a.clamp(1, 16)
    };
    let total = n * segments;
    let duration = if sr > 0.0 {
        sess.total_samples as f64 / sr
    } else {
        0.0
    };
    let alpha = if avg > 1 && duration > 0.0 {
        let block_sec = block_samples as f64 / sr;
        let tau = -block_sec / (1.0 - 1.0 / avg as f64).ln();
        let row_dt = duration / rows as f64;
        if tau > 0.0 {
            1.0 - (-row_dt / tau).exp()
        } else {
            1.0
        }
    } else {
        1.0
    }
    .clamp(0.0, 1.0);
    let max_start = (sess.total_samples as i128 - total as i128).max(0) as i64;
    let mut out = vec![0u8; rows * n];
    let mut ema: Option<Vec<f64>> = None;
    let total_i64 = total as i64;
    for r in 0..rows {
        let frac = (r as f64 + 0.5) / rows as f64;
        let center = (frac * sess.total_samples as f64).floor() as i64;
        let start = if sess.total_samples < total as u64 {
            0
        } else {
            std::cmp::max(0, std::cmp::min(max_start, center - total_i64 / 2))
        };
        let current = welch_psd(sess, start, n, segments, &window, coherent_gain)
            .unwrap_or_else(|| vec![0.0; n]);
        let ema_vec = match ema.as_mut() {
            None => {
                ema = Some(current.clone());
                current
            }
            Some(e) => {
                for (ej, cj) in e.iter_mut().zip(current.iter()) {
                    *ej += (*cj - *ej) * alpha;
                }
                e.clone()
            }
        };
        let db: Vec<f64> = ema_vec
            .iter()
            .map(|&p| 10.0 * (p + 1e-15).log10())
            .collect();
        let rel = relative_db(&db, flatten);
        let row = quantize(&rel);
        out[r * n..(r + 1) * n].copy_from_slice(&row);
    }
    let b64 = base64::engine::general_purpose::STANDARD.encode(&out);
    Ok(json!({
        "iq_id": sess.id,
        "rows": rows,
        "fft": n,
        "sample_rate": sr,
        "center_freq": sess.center_freq,
        "lo": SPECTRUM_LO_DB,
        "hi": SPECTRUM_HI_DB,
        "noise_db": 0.0,
        "data": b64,
    }))
}

// ---------------------------------------------------------------------------
// DSP helpers
// ---------------------------------------------------------------------------
/// Cheap multi-stage anti-alias decimator using cascaded block averages.
fn decimate_avg(x: &[Complex32], factor: i64) -> Vec<Complex32> {
    let mut factor = factor;
    let mut x: Vec<Complex32> = x.to_vec();
    while factor > 1 && !x.is_empty() {
        let root = ((factor as f64).sqrt().round_ties_even() as i64).max(2);
        let mut div = 1i64;
        let top = root.min(factor);
        let mut d = top;
        while d > 1 {
            if factor % d == 0 {
                div = d;
                break;
            }
            d -= 1;
        }
        if div <= 1 {
            div = factor;
        }
        let dsz = div as usize;
        let usable = (x.len() / dsz) * dsz;
        if usable == 0 {
            return Vec::new();
        }
        let mut out = Vec::with_capacity(usable / dsz);
        for chunk in x[..usable].chunks_exact(dsz) {
            let mut re = 0.0f32;
            let mut im = 0.0f32;
            for c in chunk {
                re += c.re;
                im += c.im;
            }
            out.push(Complex32::new(re / dsz as f32, im / dsz as f32));
        }
        x = out;
        factor /= div;
    }
    x
}

fn lowpass_taps(cutoff_hz: f64, sr: f64, taps: usize) -> Option<Vec<f64>> {
    let n = std::cmp::max(9, taps) | 1;
    let fc = cutoff_hz / sr;
    let mid = (n as f64 - 1.0) / 2.0;
    let step = 2.0 * std::f64::consts::PI / (n as f64 - 1.0);
    let mut h: Vec<f64> = (0..n)
        .map(|i| {
            let m = i as f64 - mid;
            let x = 2.0 * fc * m;
            let sinc = if x == 0.0 {
                1.0
            } else {
                let px = std::f64::consts::PI * x;
                px.sin() / px
            };
            let ham = 0.54 - 0.46 * (i as f64 * step).cos();
            2.0 * fc * sinc * ham
        })
        .collect();
    let total: f64 = h.iter().sum();
    if total == 0.0 {
        return None;
    }
    for v in &mut h {
        *v /= total;
    }
    Some(h)
}

/// numpy.convolve(x, h, mode="same") length is max(len(x), len(h)).
fn convolve_same_complex(x: &[Complex32], h: &[f64]) -> Vec<Complex64> {
    let m = x.len();
    let n = h.len();
    let full_len = m + n - 1;
    let out_len = std::cmp::max(m, n);
    let start = (std::cmp::min(m, n) - 1) / 2;
    let mut full = vec![Complex64::new(0.0, 0.0); full_len];
    for (k, slot) in full.iter_mut().enumerate() {
        let j0 = if k >= n { k + 1 - n } else { 0 };
        let j1 = std::cmp::min(k, m - 1);
        let mut acc = Complex64::new(0.0, 0.0);
        for j in j0..=j1 {
            let hv = h[k - j];
            acc.re += x[j].re as f64 * hv;
            acc.im += x[j].im as f64 * hv;
        }
        *slot = acc;
    }
    full[start..start + out_len].to_vec()
}

fn convolve_same_real(x: &[f32], h: &[f64]) -> Vec<f64> {
    let m = x.len();
    let n = h.len();
    let full_len = m + n - 1;
    let out_len = std::cmp::max(m, n);
    let start = (std::cmp::min(m, n) - 1) / 2;
    let mut full = vec![0.0f64; full_len];
    for (k, slot) in full.iter_mut().enumerate() {
        let j0 = if k >= n { k + 1 - n } else { 0 };
        let j1 = std::cmp::min(k, m - 1);
        let mut acc = 0.0f64;
        for j in j0..=j1 {
            acc += x[j] as f64 * h[k - j];
        }
        *slot = acc;
    }
    full[start..start + out_len].to_vec()
}

enum FilteredComplex {
    F32(Vec<Complex32>),
    F64(Vec<Complex64>),
}

fn fir_lowpass_complex(x: &[Complex32], cutoff_hz: f64, sr: f64, taps: usize) -> FilteredComplex {
    if x.len() < 8 || cutoff_hz >= sr * 0.47 || cutoff_hz <= 0.0 {
        return FilteredComplex::F32(x.to_vec());
    }
    let Some(h) = lowpass_taps(cutoff_hz, sr, taps) else {
        return FilteredComplex::F32(x.to_vec());
    };
    FilteredComplex::F64(convolve_same_complex(x, &h))
}

/// Applies the low-pass FIR (f64 convolution); when skipped, x is widened to f64
/// (equivalent to the later `astype(np.float32)` in the Python pipeline).
fn fir_lowpass_real(x: &[f32], cutoff_hz: f64, sr: f64, taps: usize) -> Vec<f64> {
    if x.len() < 8 || cutoff_hz >= sr * 0.47 || cutoff_hz <= 0.0 {
        return x.iter().map(|&v| v as f64).collect();
    }
    let Some(h) = lowpass_taps(cutoff_hz, sr, taps) else {
        return x.iter().map(|&v| v as f64).collect();
    };
    convolve_same_real(x, &h)
}

fn resample_16k(audio: &[f32], sr: f64) -> Vec<f32> {
    if audio.is_empty() || sr <= 0.0 {
        return Vec::new();
    }
    if (sr - OUTPUT_SR as f64).abs() < 1.0 {
        return audio.to_vec();
    }
    let out_len = ((audio.len() as f64 * OUTPUT_SR as f64 / sr).round_ties_even() as i64).max(1) as usize;
    let cutoff = 7000.0f64.min(sr * 0.45);
    let filtered = fir_lowpass_real(audio, cutoff, sr, 65);
    let n_src = filtered.len();
    let step = sr / OUTPUT_SR as f64;
    let mut out = Vec::with_capacity(out_len);
    for j in 0..out_len {
        let x = j as f64 * step;
        let val = if x <= 0.0 {
            filtered[0]
        } else if x >= (n_src - 1) as f64 {
            filtered[n_src - 1]
        } else {
            let i = x.floor() as usize;
            let frac = x - i as f64;
            if frac == 0.0 {
                filtered[i]
            } else {
                filtered[i] + frac * (filtered[i + 1] - filtered[i])
            }
        };
        out.push(val as f32);
    }
    out
}

fn fm_discriminate_f32(z: &[Complex32], factor: f64) -> Vec<f32> {
    let mut audio = vec![0.0f32; z.len()];
    let f32_factor = factor as f32;
    for i in 1..z.len() {
        let a = z[i];
        let b = z[i - 1];
        let pr = a.re * b.re + a.im * b.im;
        let pi = a.im * b.re - a.re * b.im;
        audio[i] = pi.atan2(pr) * f32_factor;
    }
    audio
}

fn fm_discriminate_f64(z: &[Complex64], factor: f64) -> Vec<f32> {
    let mut audio = vec![0.0f32; z.len()];
    let f32_factor = factor as f32;
    for i in 1..z.len() {
        let a = z[i];
        let b = z[i - 1];
        let pr = a.re * b.re + a.im * b.im;
        let pi = a.im * b.re - a.re * b.im;
        let disc = pi.atan2(pr) as f32;
        audio[i] = disc * f32_factor;
    }
    audio
}

pub fn demod_chunk(
    sess: &IqFile,
    start_s: f64,
    duration_s: f64,
    offset_hz: f64,
    mode: &str,
    bw_hz: Option<f64>,
) -> Result<Vec<u8>, IqError> {
    let mode_l = if mode.is_empty() {
        "nfm".to_string()
    } else {
        mode.to_lowercase()
    };
    if !ANALOG_MODES.contains(&mode_l.as_str()) {
        return Err(IqError::invalid(format!(
            "режим {mode_l} не підтримується для IQ-плеєра"
        )));
    }
    if !start_s.is_finite() || duration_s.is_nan() || offset_hz.is_nan() {
        // Python float() accepts these; NaN reaches clamps below and is handled
        // the same way, so nothing to do here.
    }
    let sr = sess.sample_rate;
    // max(0.05, min(5.0, duration)) with Python's min/max NaN behaviour
    let duration = duration_s.min(5.0).max(0.05);
    if offset_hz.abs() > sr * 0.5 {
        return Err(IqError::invalid("VFO поза смугою IQ-файлу"));
    }
    let bw_in = match bw_hz {
        Some(v) if v != 0.0 => v,
        _ => default_bw(&mode_l),
    };
    let bw = bw_in.min(250_000.0).min(sr * 0.95).max(500.0);
    let out_samples = (duration * OUTPUT_SR as f64).round_ties_even() as i64;
    if out_samples <= 0 {
        return Ok(Vec::new());
    }
    let out_samples = out_samples as usize;
    let zeros = || vec![0u8; out_samples * 2];

    let start_sample = ((if start_s.is_nan() { 0.0 } else { start_s.max(0.0) }) * sr).round_ties_even() as i64;
    let total = sess.total_samples as i64;
    let count = ((duration * sr).round_ties_even() as i64).min(total - start_sample);
    if count < 16 {
        return Ok(zeros());
    }
    let iq = read_iq(sess, start_sample, count);
    if iq.len() < 16 {
        return Ok(zeros());
    }

    // Digital mixing to the VFO offset using absolute sample indices keeps the
    // local oscillator phase continuous between consecutive chunk requests.
    let phase_step = -2.0 * std::f64::consts::PI * offset_hz / sr;
    let mut z: Vec<Complex32> = Vec::with_capacity(iq.len());
    for (i, s) in iq.iter().enumerate() {
        let n_abs = (start_sample + i as i64) as f64;
        let theta = phase_step * n_abs;
        let mix = Complex32::new(theta.cos() as f32, theta.sin() as f32);
        z.push(Complex32::new(
            s.re * mix.re - s.im * mix.im,
            s.re * mix.im + s.im * mix.re,
        ));
    }

    let decim = if mode_l == "wfm" {
        ((sr / 240_000.0).round_ties_even() as i64).max(1)
    } else {
        ((sr / 48_000.0).round_ties_even() as i64).max(1)
    };
    let work_sr = sr / decim as f64;
    let z = decimate_avg(&z, decim);
    if z.len() < 8 {
        return Ok(zeros());
    }

    let audio: Vec<f32> = match mode_l.as_str() {
        "usb" | "lsb" => {
            let n = z.len();
            let mut planner = FftPlanner::<f32>::new();
            let fft = planner.plan_fft_forward(n);
            let mut buf = z.clone();
            fft.process(&mut buf);
            // np.fft.fftfreq(n, d=1.0/work_sr)
            let p = 1.0 / (n as f64 * (1.0 / work_sr));
            let half = (bw * 0.5).max(300.0);
            let upper = (n - 1) / 2;
            for (k, v) in buf.iter_mut().enumerate() {
                let freq = if k <= upper {
                    k as f64 * p
                } else {
                    (k as f64 - n as f64) * p
                };
                let keep = if mode_l == "usb" {
                    freq >= 0.0 && freq <= half
                } else {
                    freq <= 0.0 && freq >= -half
                };
                if !keep {
                    *v = Complex32::new(0.0, 0.0);
                }
            }
            let ifft = planner.plan_fft_inverse(n);
            ifft.process(&mut buf);
            let inv_n = 1.0 / n as f32;
            buf.iter().map(|v| (v.re * inv_n) * 2.0).collect()
        }
        "am" => {
            let cutoff = (bw * 0.5).min(work_sr * 0.46).max(500.0);
            let env: Vec<f32> = match fir_lowpass_complex(&z, cutoff, work_sr, 65) {
                FilteredComplex::F32(v) => v.iter().map(|c| c.norm()).collect(),
                FilteredComplex::F64(v) => v.iter().map(|c| c.norm() as f32).collect(),
            };
            let mean_env = (env.iter().map(|&v| v as f64).sum::<f64>() / env.len() as f64) as f32;
            let mut audio32: Vec<f32> = env.iter().map(|&v| v - mean_env).collect();
            let cutoff2 = (bw * 0.5).max(2500.0).min(6500.0).min(work_sr * 0.45);
            let filtered = fir_lowpass_real(&audio32, cutoff2, work_sr, 65);
            audio32 = filtered.iter().map(|&v| (v * 2.0) as f32).collect();
            audio32
        }
        "nfm" => {
            let bw_eff = bw.min(work_sr * 0.92);
            let cutoff = (bw_eff * 0.5).max(500.0);
            let dev = (bw_eff * 0.4).clamp(1000.0, 5000.0);
            let factor = work_sr / (2.0 * std::f64::consts::PI * dev);
            let disc = match fir_lowpass_complex(&z, cutoff, work_sr, 65) {
                FilteredComplex::F32(v) => fm_discriminate_f32(&v, factor),
                FilteredComplex::F64(v) => fm_discriminate_f64(&v, factor),
            };
            let filtered = fir_lowpass_real(&disc, 3400.0f64.min(work_sr * 0.45), work_sr, 65);
            filtered.iter().map(|&v| v as f32).collect()
        }
        _ => {
            // wfm
            let cutoff = (bw * 0.5).min(work_sr * 0.46).max(500.0);
            let factor = work_sr / (2.0 * std::f64::consts::PI * 75_000.0);
            match fir_lowpass_complex(&z, cutoff, work_sr, 65) {
                FilteredComplex::F32(v) => fm_discriminate_f32(&v, factor),
                FilteredComplex::F64(v) => fm_discriminate_f64(&v, factor),
            }
        }
    };

    let mut audio16 = resample_16k(&audio, work_sr);
    if !audio16.is_empty() {
        let n = audio16.len();
        let mean = (audio16.iter().map(|&v| v as f64).sum::<f64>() / n as f64) as f32;
        for v in &mut audio16 {
            *v -= mean;
        }
        let rms = (audio16
            .iter()
            .map(|&v| (v as f64) * (v as f64))
            .sum::<f64>()
            / n as f64)
            .sqrt();
        if rms > 1e-6 {
            let gain = (0.18 / rms).clamp(0.25, 12.0) as f32;
            for v in &mut audio16 {
                *v *= gain;
            }
        }
    }
    if audio16.len() < out_samples {
        audio16.resize(out_samples, 0.0);
    } else {
        audio16.truncate(out_samples);
    }
    let mut out = Vec::with_capacity(out_samples * 2);
    for v in audio16 {
        let c = v.clamp(-1.0, 1.0);
        let r = (c * 32767.0f32).round_ties_even() as i32;
        let s = (r as i16).to_le_bytes();
        out.extend_from_slice(&s);
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// Digital voice playback (P25 / DMR / NXDN / NXDN96 through DSD-FME)
// ---------------------------------------------------------------------------
const DIGITAL_CHUNK_SR: usize = 48_000;
const DIGITAL_SESSION_IDLE: Duration = Duration::from_secs(20);
const DIGITAL_MAX_SESSIONS: usize = 6;

struct DigitalSession {
    decoder: Arc<DsdFmeDecoder>,
    next_start: f64,
    last_used: Instant,
}

fn digital_sessions() -> &'static tokio::sync::Mutex<HashMap<String, DigitalSession>> {
    static SESSIONS: OnceLock<tokio::sync::Mutex<HashMap<String, DigitalSession>>> = OnceLock::new();
    SESSIONS.get_or_init(|| tokio::sync::Mutex::new(HashMap::new()))
}

/// Build the 48 kHz FM-discriminator PCM16 stream DSD-FME expects from a slice
/// of the IQ recording (VFO offset applied, decimated to ~48 kHz, bandwidth
/// filtered and frequency-discriminated, matching the live tuner pipeline).
fn digital_discriminator_pcm(
    sess: &IqFile,
    start_s: f64,
    duration_s: f64,
    offset_hz: f64,
    bw: f64,
) -> Vec<u8> {
    let sr = sess.sample_rate;
    if !(sr > 0.0) || duration_s <= 0.0 {
        return Vec::new();
    }
    let start_sample = (start_s.max(0.0) * sr).round_ties_even() as i64;
    let total = sess.total_samples as i64;
    let count = ((duration_s * sr).round_ties_even() as i64).min(total - start_sample);
    if count < 16 {
        return Vec::new();
    }
    let iq = read_iq(sess, start_sample, count);
    if iq.len() < 16 {
        return Vec::new();
    }
    let phase_step = -2.0 * std::f64::consts::PI * offset_hz / sr;
    let mut mixed: Vec<Complex32> = Vec::with_capacity(iq.len());
    for (i, s) in iq.iter().enumerate() {
        let n_abs = (start_sample + i as i64) as f64;
        let theta = phase_step * n_abs;
        let mix = Complex32::new(theta.cos() as f32, theta.sin() as f32);
        mixed.push(Complex32::new(
            s.re * mix.re - s.im * mix.im,
            s.re * mix.im + s.im * mix.re,
        ));
    }
    let decim = ((sr / DIGITAL_CHUNK_SR as f64).round_ties_even() as i64).max(1);
    let work_sr = sr / decim as f64;
    let mut z = decimate_avg(&mixed, decim);
    if z.len() < 8 {
        return Vec::new();
    }
    let cutoff = (bw * 0.5).min(work_sr * 0.45).max(500.0);
    z = match fir_lowpass_complex(&z, cutoff, work_sr, 65) {
        FilteredComplex::F32(v) => v,
        FilteredComplex::F64(v) => v
            .into_iter()
            .map(|c| Complex32::new(c.re as f32, c.im as f32))
            .collect(),
    };
    let scale = work_sr / (2.0 * std::f64::consts::PI) * 1.5;
    let mut inst: Vec<f64> = Vec::with_capacity(z.len().saturating_sub(1));
    for i in 1..z.len() {
        let a = z[i];
        let b = z[i - 1];
        let pr = a.re * b.re + a.im * b.im;
        let pi = a.im * b.re - a.re * b.im;
        inst.push((pi as f64).atan2(pr as f64) * scale);
    }
    if inst.is_empty() {
        return Vec::new();
    }
    let src_n = inst.len();
    let out_n = ((count as f64 * DIGITAL_CHUNK_SR as f64 / sr).round_ties_even() as i64).max(1) as usize;
    let mut out = Vec::with_capacity(out_n * 2);
    for i in 0..out_n {
        let pos = i as f64 * src_n as f64 / out_n as f64;
        let lo = (pos.floor() as usize).min(src_n - 1);
        let hi = (lo + 1).min(src_n - 1);
        let frac = pos - lo as f64;
        let v = (inst[lo] * (1.0 - frac) + inst[hi] * frac).clamp(-32767.0, 32767.0);
        out.extend_from_slice(&(v as i16).to_le_bytes());
    }
    out
}

/// Demodulate a chunk of a digital voice mode using a persistent DSD-FME
/// process per (IQ session, mode, VFO, bandwidth). Sequential chunk requests
/// reuse the decoder so trunk/slot sync survives across chunk boundaries; a
/// seek (non-contiguous `start_s`) restarts it with a short warm-up pre-roll.
pub async fn demod_chunk_digital(
    sess: &IqFile,
    start_s: f64,
    duration_s: f64,
    offset_hz: f64,
    mode: &str,
    bw_hz: Option<f64>,
) -> Result<Vec<u8>, IqError> {
    let mode_l = mode.trim().to_lowercase();
    if !DIGITAL_MODES.contains(&mode_l.as_str()) {
        return Err(IqError::invalid(format!(
            "режим {mode_l} не підтримується для IQ-плеєра"
        )));
    }
    let sr = sess.sample_rate;
    if !(sr > 0.0) {
        return Err(IqError::invalid("некоректна частота дискретизації IQ"));
    }
    let duration = duration_s.min(5.0).max(0.05);
    if offset_hz.abs() > sr * 0.5 {
        return Err(IqError::invalid("VFO поза смугою IQ-файлу"));
    }
    let bw_in = match bw_hz {
        Some(v) if v != 0.0 => v,
        _ => default_bw(&mode_l),
    };
    let bw = bw_in.min(250_000.0).min(sr * 0.95).max(500.0);
    let out_samples = (duration * OUTPUT_SR as f64).round_ties_even() as i64;
    if out_samples <= 0 {
        return Ok(Vec::new());
    }
    let target_bytes = out_samples as usize * 2;
    let start = if start_s.is_nan() { 0.0 } else { start_s.max(0.0) };
    let key = format!("{}|{}|{:.1}|{:.1}", sess.id, mode_l, offset_hz, bw);

    let mut map = digital_sessions().lock().await;
    let expired: Vec<String> = map
        .iter()
        .filter(|(k, s)| *k != &key && s.last_used.elapsed() > DIGITAL_SESSION_IDLE)
        .map(|(k, _)| k.clone())
        .collect();
    for k in expired {
        if let Some(old) = map.remove(&k) {
            old.decoder.stop().await;
        }
    }

    let reuse = map
        .get(&key)
        .map(|s| {
            s.decoder.alive()
                && (s.next_start - start).abs() <= 0.05
        })
        .unwrap_or(false);
    let mut fresh = false;
    if !reuse {
        fresh = true;
        if let Some(old) = map.remove(&key) {
            old.decoder.stop().await;
        }
        if map.len() >= DIGITAL_MAX_SESSIONS {
            if let Some(oldest) = map
                .iter()
                .min_by_key(|(_, s)| s.last_used)
                .map(|(k, _)| k.clone())
            {
                if let Some(old) = map.remove(&oldest) {
                    old.decoder.stop().await;
                }
            }
        }
        let on_tune: TuneCallback = Arc::new(|_| Box::pin(async { false }));
        let get_freq: GetFreqCallback = Arc::new(|| 0);
        let decoder = DsdFmeDecoder::new(&mode_l, false, on_tune, get_freq)
            .map_err(|e| IqError::invalid(format!("DSD-FME: {e}")))?;
        decoder
            .start()
            .await
            .map_err(|e| IqError::invalid(format!("DSD-FME: {e}")))?;
        let decoder = Arc::new(decoder);
        if start > 0.05 {
            let pre = 0.5f64.min(start);
            let warm = digital_discriminator_pcm(sess, start - pre, pre, offset_hz, bw);
            if !warm.is_empty() {
                decoder.feed(&warm);
                tokio::time::sleep(Duration::from_millis(110)).await;
                decoder.clear_output();
            }
        }
        let cleanup_decoder = decoder.clone();
        map.insert(
            key.clone(),
            DigitalSession {
                decoder,
                next_start: start,
                last_used: Instant::now(),
            },
        );
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(5)).await;
                if !cleanup_decoder.alive() {
                    break;
                }
                let idle = {
                    let guard = digital_sessions().lock().await;
                    match guard.values().find(|s| Arc::ptr_eq(&s.decoder, &cleanup_decoder)) {
                        Some(s) => s.last_used.elapsed() > DIGITAL_SESSION_IDLE,
                        None => true,
                    }
                };
                if !idle {
                    continue;
                }
                let removed = {
                    let mut guard = digital_sessions().lock().await;
                    let key = guard
                        .iter()
                        .find(|(_, s)| Arc::ptr_eq(&s.decoder, &cleanup_decoder))
                        .map(|(k, _)| k.clone());
                    key.and_then(|k| guard.remove(&k))
                };
                if let Some(old) = removed {
                    old.decoder.stop().await;
                } else {
                    cleanup_decoder.stop().await;
                }
                break;
            }
        });
    }
    let session = map
        .get_mut(&key)
        .ok_or_else(|| IqError::invalid("DSD-FME session unavailable"))?;
    let disc = digital_discriminator_pcm(sess, start, duration, offset_hz, bw);
    if !disc.is_empty() {
        session.decoder.feed(&disc);
    }
    let out = session
        .decoder
        .read_pcm16_wait(
            target_bytes,
            if fresh { Duration::from_millis(220) } else { Duration::from_millis(140) },
        )
        .await;
    session.next_start = start + duration;
    session.last_used = Instant::now();
    if out.len() == target_bytes {
        Ok(out)
    } else if out.len() > target_bytes {
        Ok(out[..target_bytes].to_vec())
    } else {
        let mut padded = out;
        padded.resize(target_bytes, 0);
        Ok(padded)
    }
}

// ---------------------------------------------------------------------------
// Offline signal finder
// ---------------------------------------------------------------------------
fn round_py(x: f64, ndigits: i32) -> f64 {
    if !x.is_finite() {
        return x;
    }
    let text = match ndigits {
        0 => format!("{:.0}", x),
        1 => format!("{:.1}", x),
        n if n > 0 => format!("{:.*}", n as usize, x),
        _ => format!("{:.0}", x),
    };
    text.parse::<f64>().unwrap_or(x)
}

pub fn scan_file(sess: &IqFile, fft: i64, threshold_db: f64) -> Result<Value, IqError> {
    let n = power_of_two(fft, 256, 8192);
    let blocks = 48usize;
    let sr = sess.sample_rate;
    let max_start = sess.total_samples.saturating_sub(n as u64) as f64;
    let mut power = vec![0.0f64; n];
    let mut used = 0usize;
    let window = hann_f32(n);
    let mut planner = FftPlanner::<f32>::new();
    let plan = planner.plan_fft_forward(n);
    let half = n / 2;
    for i in 0..blocks {
        let start_f = (max_start * (i as f64 / (blocks - 1).max(1) as f64)).round_ties_even();
        let start = start_f as i64;
        let mut iq = read_iq(sess, start, n as i64);
        if iq.len() < n {
            if iq.is_empty() {
                continue;
            }
            iq.resize(n, Complex32::new(0.0, 0.0));
        }
        let mut buf: Vec<Complex32> = (0..n)
            .map(|k| {
                let c = iq[k];
                let w = window[k];
                Complex32::new(c.re * w, c.im * w)
            })
            .collect();
        plan.process(&mut buf);
        for j in 0..n {
            let v = buf[(j + half) % n];
            let mag = v.norm();
            let sq = mag * mag; // f32 square like np.abs(spec) ** 2
            power[j] += sq as f64;
        }
        used += 1;
    }
    if used == 0 {
        return Ok(json!({
            "iq_id": sess.id,
            "signals": [],
            "fft": n,
            "threshold_db": threshold_db,
        }));
    }
    let used_f = used as f64;
    for p in &mut power {
        *p /= used_f;
    }
    let db: Vec<f64> = power.iter().map(|&p| 10.0 * (p + 1e-15).log10()).collect();
    let noise_db = analysis::median(&db);
    let rel: Vec<f64> = db.iter().map(|&d| d - noise_db).collect();
    let bin_hz = sr / n as f64;
    let mut peaks: Vec<(f64, usize, i64)> = Vec::new();
    if n > 6 {
        for k in 3..n - 3 {
            let level = rel[k];
            if level < threshold_db {
                continue;
            }
            let mut left_max = f64::NEG_INFINITY;
            for j in k - 3..k {
                if rel[j] > left_max {
                    left_max = rel[j];
                }
            }
            let mut right_max = f64::NEG_INFINITY;
            for j in k + 1..k + 4 {
                if rel[j] > right_max {
                    right_max = rel[j];
                }
            }
            if !(level >= left_max && level >= right_max) {
                continue;
            }
            let mut left = k;
            while left > 0 && rel[left] > level - 6.0 {
                left -= 1;
            }
            let mut right = k;
            while right < n - 1 && rel[right] > level - 6.0 {
                right += 1;
            }
            peaks.push((level, k, std::cmp::max(1, (right - left) as i64)));
        }
    }
    peaks.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| b.1.cmp(&a.1))
            .then_with(|| b.2.cmp(&a.2))
    });
    let min_sep = (bin_hz * 8.0).max(8000.0);
    let mut picked: Vec<Value> = Vec::new();
    let mut picked_offsets: Vec<f64> = Vec::new();
    for (level, k, width_bins) in peaks {
        let offset_hz = (k as f64 - n as f64 / 2.0 + 0.5) * bin_hz;
        if picked_offsets.iter().any(|o| (offset_hz - *o).abs() < min_sep) {
            continue;
        }
        let freq_hz = if sess.center_freq != 0.0 {
            json!(sess.center_freq + offset_hz)
        } else {
            Value::Null
        };
        picked.push(json!({
            "offset_hz": offset_hz,
            "freq_hz": freq_hz,
            "db": round_py(level, 1),
            "bandwidth_hz": round_py(width_bins as f64 * bin_hz, 0),
        }));
        picked_offsets.push(offset_hz);
        if picked.len() >= 32 {
            break;
        }
    }
    Ok(json!({
        "iq_id": sess.id,
        "signals": picked,
        "fft": n,
        "threshold_db": threshold_db,
        "sample_rate": sr,
        "center_freq": sess.center_freq,
    }))
}

#[cfg(test)]
#[path = "iq_tests.rs"]
mod tests;
