// SPDX-License-Identifier: GPL-3.0-or-later
//! Configuration for the SDR Scan server (port of app/config.py).
//! Priority: environment variable > server config.json > built-in default.
use crate::analysis::{builtin_record_filters, normalize_record_filter, RecordFilter};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::env;
use std::fs;
use std::net::UdpSocket;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};

pub const DEFAULT_PORT: u16 = 47391;
pub const AUDIO_SR: u32 = 16000;
pub const AUDIO_CODEC: &str = "pcm_s16le";

pub fn defaults() -> Map<String, Value> {
    let v = json!({
        "host": "0.0.0.0",
        "port": DEFAULT_PORT,
        "backend": "auto",
        "rtl_tcp_host": "127.0.0.1",
        "rtl_tcp_port": 1234,
        "rtl_tcp_endpoints": "",
        "rtl_sample_rate": 240000,
        "rtl_gain": "auto",
        "auto_rtl_tcp": true,
        "rtl_tcp_exe": "",
        "rtl_tcp_endpoints_file": "",
        "multi_overlap_percent": 25.0,
        "sdrplay_serial": "",
        "sdrplay_sample_rate": 2400000,
        "sdrplay_ppm": 0.0,
        "fobos_serial": "",
        "fobos_sample_rate": 8000000,
        "hackrf_serial": "",
        "hackrf_sample_rate": 8000000,
        "b200_serial": "",
        "b200_sample_rate": 8000000,
        "b200_antenna": "",
        "b200_args": "",
        "b200_wire_format": "",
        "mock_folder": "",
        "mock_stations": 4,
        "mock_modulation": "random",
        "mock_snr_db": 22.0,
        "mock_seed": 0,
        "mock_subdirs": true,
        "mock_hop": false,
        "noise_gate": true,
        "noise_flatness": 0.50,
        "wideband_scan_channels": 3,
        "wideband_scan_dwell_ms": 120,
        // Wideband tile width as a percentage of the current receiver span
        // (0 = legacy auto: 84 % of span capped at 16.8 MHz). E.g. 84 at a
        // 50 MHz span gives a 42 MHz tile; at 20 MHz span it gives 16.8 MHz.
        "wideband_tile_percent": 0,
        // Peak-mode channel picking: true = use the profile frequency closest
        // to the visible peak centre; false = legacy lowest-frequency tie.
        "wideband_nearest_peak": false,
        "wideband_peak_scan": true,
        "wideband_peak_observe_ms": 500,
        "data_dir": "",
        "iq_recordings_dir": "",
        "retention_hours": 72,
        "max_record_seconds": 300,
        "dsd_trunking": true,
        "dsd_channel_map": "",
        "dsd_group_list": "",
        "spectrum_fft": 1024,
        "sample_rate": 2400000,
        "bandwidth_by_mode": {"wfm": 200000, "dmr": 12500, "nxdn": 8000, "nxdn96": 12500},
        "spectrum_avg": 8,
        "spectrum_flatten": false,
        "spectrum_fps": "auto",
        "channel_filter_window": "blackman-harris-4",
        "channel_filter_order": 0,
        "filter_audio": true,
        "device_roles": {},
        "device_rates": {},
        "device_gains": {},
        "device_gain_profiles": {},
        "device_options": {},
        "record_filter": {},
        "record_filter_presets": {}
    });
    match v {
        Value::Object(m) => m,
        _ => unreachable!(),
    }
}

#[derive(Clone, Debug)]
pub struct ReceiverSettings {
    pub fft: usize,
    pub sample_rate: u32,
    pub bandwidth_by_mode: HashMap<String, u32>,
    pub avg: i64,
    pub flatten: bool,
    pub spectrum_fps: String,
    pub filter_window: String,
    pub filter_order: i64,
    pub filter_audio: bool,
    pub device_roles: HashMap<String, String>,
    pub device_rates: HashMap<String, u32>,
    pub device_gains: HashMap<String, Option<f64>>,
    pub device_gain_profiles: HashMap<String, Value>,
    pub device_options: HashMap<String, Value>,
}

#[derive(Clone, Debug)]
pub struct LastTune {
    pub lo: u64,
    pub offset: f64,
    pub mode: String,
}

pub struct Config {
    pub base_dir: PathBuf,
    pub config_path: PathBuf,
    pub data_dir: PathBuf,
    pub audio_dir: PathBuf,
    pub db_path: PathBuf,
    pub profile_path: PathBuf,
    pub state_path: PathBuf,
    pub last_tune_path: PathBuf,
    raw: Mutex<Map<String, Value>>,
    iq_dir: Mutex<PathBuf>,
    record_filter_cache: Mutex<Option<RecordFilter>>,
    pub host: String,
    pub port: u16,
    pub backend: String,
    pub rtl_tcp_host: String,
    pub rtl_tcp_port: u16,
    pub rtl_tcp_endpoints: String,
    pub rtl_tcp_endpoints_file: String,
    pub rtl_tcp_exe: String,
    pub rtl_sample_rate: u32,
    pub rtl_gain: Option<f64>,
    pub auto_rtl_tcp: bool,
    pub multi_overlap_percent: f64,
    pub sdrplay_serial: String,
    pub sdrplay_sample_rate: u32,
    pub sdrplay_ppm: f64,
    pub fobos_serial: String,
    pub fobos_sample_rate: u32,
    pub hackrf_serial: String,
    pub hackrf_sample_rate: u32,
    pub b200_serial: String,
    pub b200_sample_rate: u32,
    pub b200_antenna: String,
    pub b200_args: String,
    pub b200_wire_format: String,
    pub max_record_seconds: u64,
    pub retention_hours: u64,
    pub purge_interval_seconds: u64,
    pub noise_gate: AtomicBool,
    pub wideband_scan_channels: AtomicU32,
    pub wideband_scan_dwell_ms: AtomicU32,
    pub wideband_peak_scan: AtomicBool,
    pub wideband_peak_observe_ms: AtomicU64,
    /// Tile width percent of span (0 = legacy auto). Stored as f64 bits.
    pub wideband_tile_percent: AtomicU64,
    /// Pick the profile frequency nearest to the visible peak centre.
    pub wideband_nearest_peak: AtomicBool,
    pub dsd_trunking: bool,
    pub dsd_channel_map: String,
    pub dsd_group_list: String,
}

static GLOBAL: OnceLock<Arc<Config>> = OnceLock::new();

pub fn global() -> &'static Arc<Config> {
    GLOBAL.get().expect("config not initialized")
}

pub fn is_initialized() -> bool {
    GLOBAL.get().is_some()
}

fn env_str(name: &str) -> Option<String> {
    env::var(name).ok()
}

fn parse_bool(raw: &str, default: bool) -> bool {
    match raw.trim().to_lowercase().as_str() {
        "1" | "true" | "yes" | "on" => true,
        "0" | "false" | "no" | "off" => false,
        _ => default,
    }
}

fn val_str(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

fn parse_u32(v: &Value, default: u32) -> u32 {
    match v {
        Value::Number(n) => n.as_f64().map(|x| x as u32).unwrap_or(default),
        Value::String(s) => s.trim().parse::<f64>().map(|x| x as u32).unwrap_or(default),
        _ => default,
    }
}

fn parse_u64(v: &Value, default: u64) -> u64 {
    match v {
        Value::Number(n) => n.as_f64().map(|x| x.max(0.0) as u64).unwrap_or(default),
        Value::String(s) => s.trim().parse::<f64>().map(|x| x.max(0.0) as u64).unwrap_or(default),
        _ => default,
    }
}

fn parse_f64(v: &Value, default: f64) -> f64 {
    match v {
        Value::Number(n) => n.as_f64().unwrap_or(default),
        Value::String(s) => s.trim().replace(',', ".").parse::<f64>().unwrap_or(default),
        _ => default,
    }
}

/// Merge the explicit b200_wire_format option into `b200_args` as
/// `otw_format=sc8/sc12` (the bridge parses it before calling UHD).
pub fn b200_effective_args(cfg: &Config) -> String {
    let wire = cfg.b200_wire_format.trim().to_ascii_lowercase();
    if wire.is_empty() {
        return cfg.b200_args.clone();
    }
    let mut parts: Vec<String> = cfg
        .b200_args
        .split(',')
        .map(str::trim)
        .filter(|p| !p.is_empty())
        .filter(|p| !p.to_ascii_lowercase().starts_with("otw_format="))
        .map(str::to_string)
        .collect();
    if wire != "sc16" {
        parts.push(format!("otw_format={wire}"));
    }
    parts.join(",")
}

pub fn normalize_filter_window(raw: &str) -> String {
    let text = raw.trim().to_lowercase().replace('_', "-").replace(' ', "-");
    match text.as_str() {
        "bh4" | "blackmanharris4" | "blackman-harris4" | "blackman-harris-4" => "blackman-harris-4",
        "bh7" | "blackmanharris7" | "blackman-harris7" | "blackman-harris-7" => "blackman-harris-7",
        "blackman" => "blackman",
        "hamming" => "hamming",
        "hann" | "hanning" | "hann-poisson" => "hann",
        "rectangular" | "none" => "none",
        _ => "blackman-harris-4",
    }
    .to_string()
}

pub fn normalize_filter_order(raw: Option<&Value>) -> i64 {
    let Some(v) = raw else { return 0 };
    let text = match v {
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.trim().to_lowercase(),
        _ => return 0,
    };
    if text.is_empty() || text == "auto" || text == "0" || text == "none" {
        return 0;
    }
    let Ok(val) = text.replace(',', ".").parse::<f64>() else {
        return 0;
    };
    let value = val.round() as i64;
    if value < 32 || value > 4096 {
        return 0;
    }
    value
}

pub fn normalize_spectrum_fps(raw: Option<&Value>) -> String {
    const CHOICES: [&str; 7] = ["auto", "5", "10", "12", "15", "20", "30"];
    let Some(v) = raw else {
        return "auto".into();
    };
    let text = match v {
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.trim().to_lowercase(),
        _ => return "auto".into(),
    };
    if text.is_empty() || text == "auto" || text == "0" || text == "none" || text == "off" {
        return "auto".into();
    }
    let Ok(value) = text.replace(',', ".").parse::<f64>() else {
        return "auto".into();
    };
    if !(value > 0.0) || !value.is_finite() {
        return "auto".into();
    }
    let choice = format!("{}", value.round() as i64);
    if CHOICES.contains(&choice.as_str()) {
        choice
    } else {
        "auto".into()
    }
}

fn load_raw(config_path: &Path) -> Map<String, Value> {
    let mut out = defaults();
    if let Ok(text) = fs::read_to_string(config_path) {
        let text = text.trim_start_matches('\u{feff}');
        if let Ok(Value::Object(raw)) = serde_json::from_str::<Value>(text) {
            for (k, v) in raw {
                out.insert(k, v);
            }
        }
    }
    out
}

fn atomic_write(path: &Path, content: &str) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, content)?;
    match fs::rename(&tmp, path) {
        Ok(()) => Ok(()),
        Err(_) => {
            // Windows rename over an existing file can fail; retry via remove+rename.
            let _ = fs::remove_file(path);
            fs::rename(&tmp, path)
        }
    }
}

static INIT_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

impl Config {
    pub fn init() -> Arc<Config> {
        if let Some(c) = GLOBAL.get() {
            return c.clone();
        }
        let _init_guard = INIT_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(c) = GLOBAL.get() {
            return c.clone();
        }
        let exe_dir = env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|x| x.to_path_buf()))
            .unwrap_or_else(|| PathBuf::from("."));
        let base_dir = if let Ok(home) = env::var("SDRSCAN_HOME") {
            PathBuf::from(home)
        } else if cfg!(windows) {
            env::var("LOCALAPPDATA")
                .map(|d| PathBuf::from(d).join("SdrScan"))
                .unwrap_or_else(|_| exe_dir.clone())
        } else {
            exe_dir.clone()
        };
        let config_path = env::var("SDRSCAN_CONFIG")
            .map(PathBuf::from)
            .unwrap_or_else(|_| base_dir.join("config.json"));
        let raw = load_raw(&config_path);
        // Ensure config file exists with defaults (like config._ensure_file).
        if !config_path.exists() {
            if let Ok(text) = serde_json::to_string_pretty(&Value::Object(raw.clone())) {
                let _ = fs::create_dir_all(config_path.parent().unwrap_or(Path::new(".")));
                let _ = fs::write(&config_path, format!("{text}\n"));
            }
        }
        let get = |env_name: &str, key: &str| -> Value {
            if let Ok(v) = env::var(env_name) {
                Value::String(v)
            } else {
                raw.get(key).cloned().unwrap_or(Value::Null)
            }
        };
        let host = val_str(&get("SDRSCAN_HOST", "host"));
        let port = parse_u32(&get("SDRSCAN_PORT", "port"), DEFAULT_PORT as u32) as u16;
        let backend = val_str(&get("SDRSCAN_BACKEND", "backend")).trim().to_lowercase();
        let rtl_tcp_host = val_str(&get("SDRSCAN_RTL_TCP_HOST", "rtl_tcp_host"));
        let rtl_tcp_port = parse_u32(&get("SDRSCAN_RTL_TCP_PORT", "rtl_tcp_port"), 1234) as u16;
        let rtl_tcp_endpoints = val_str(&get("SDRSCAN_RTL_TCP_ENDPOINTS", "rtl_tcp_endpoints"))
            .trim()
            .to_string();
        let rtl_tcp_exe = env::var("SDRSCAN_RTL_TCP_EXE").unwrap_or_else(|_| {
            raw.get("rtl_tcp_exe").map(val_str).unwrap_or_default().trim().to_string()
        });
        let rtl_tcp_endpoints_file = env::var("SDRSCAN_RTL_TCP_ENDPOINTS_FILE")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .or_else(|| raw.get("rtl_tcp_endpoints_file").map(val_str))
            .unwrap_or_default()
            .trim()
            .to_string();
        let rtl_sample_rate = parse_u32(&get("SDRSCAN_RTL_SAMPLE_RATE", "rtl_sample_rate"), 240_000);
        let rtl_gain = {
            let text = val_str(&get("SDRSCAN_RTL_GAIN", "rtl_gain")).trim().to_lowercase();
            if text.is_empty() || text == "auto" {
                None
            } else {
                text.replace(',', ".").parse::<f64>().ok()
            }
        };
        let auto_rtl_tcp = parse_bool(&val_str(&get("SDRSCAN_AUTO_RTL", "auto_rtl_tcp")), true);
        let multi_overlap_percent =
            parse_f64(&get("SDRSCAN_MULTI_OVERLAP", "multi_overlap_percent"), 25.0).clamp(0.0, 50.0);
        let sdrplay_serial = val_str(&get("SDRSCAN_SDRPLAY_SERIAL", "sdrplay_serial")).trim().to_string();
        let sdrplay_sample_rate = parse_u32(&get("SDRSCAN_SDRPLAY_SAMPLE_RATE", "sdrplay_sample_rate"), 2_400_000);
        let sdrplay_ppm = parse_f64(&get("SDRSCAN_SDRPLAY_PPM", "sdrplay_ppm"), 0.0);
        let fobos_serial = val_str(&get("SDRSCAN_FOBOS_SERIAL", "fobos_serial")).trim().to_string();
        let fobos_sample_rate = parse_u32(&get("SDRSCAN_FOBOS_SAMPLE_RATE", "fobos_sample_rate"), 8_000_000);
        let hackrf_serial = val_str(&get("SDRSCAN_HACKRF_SERIAL", "hackrf_serial")).trim().to_string();
        let hackrf_sample_rate =
            parse_u32(&get("SDRSCAN_HACKRF_SAMPLE_RATE", "hackrf_sample_rate"), 8_000_000).clamp(2_000_000, 20_000_000);
        let b200_serial = val_str(&get("SDRSCAN_B200_SERIAL", "b200_serial")).trim().to_string();
        let b200_sample_rate =
            parse_u32(&get("SDRSCAN_B200_SAMPLE_RATE", "b200_sample_rate"), 8_000_000).clamp(1_000_000, 56_000_000);
        let b200_antenna = val_str(&get("SDRSCAN_B200_ANTENNA", "b200_antenna")).trim().to_string();
        let b200_args = val_str(&get("SDRSCAN_B200_ARGS", "b200_args")).trim().to_string();
        let mut b200_wire_format =
            val_str(&get("SDRSCAN_B200_WIRE_FORMAT", "b200_wire_format")).trim().to_ascii_lowercase();
        if !matches!(b200_wire_format.as_str(), "sc16" | "sc12" | "sc8") {
            b200_wire_format.clear();
        }
        let noise_gate = parse_bool(&val_str(&get("SDRSCAN_NOISE_GATE", "noise_gate")), true);
        let wideband_scan_channels =
            parse_u32(&get("SDRSCAN_WIDEBAND_SCAN_CHANNELS", "wideband_scan_channels"), 3).clamp(0, 32);
        let wideband_scan_dwell_ms =
            parse_u32(&get("SDRSCAN_WIDEBAND_SCAN_DWELL_MS", "wideband_scan_dwell_ms"), 120).clamp(50, 10_000);
        let wideband_tile_percent_raw =
            parse_f64(&get("SDRSCAN_WIDEBAND_TILE_PERCENT", "wideband_tile_percent"), 0.0);
        let wideband_tile_percent = normalize_tile_percent(wideband_tile_percent_raw);
        let wideband_nearest_peak = parse_bool(
            &val_str(&get("SDRSCAN_WIDEBAND_NEAREST_PEAK", "wideband_nearest_peak")),
            false,
        );
        let wideband_peak_scan = parse_bool(&val_str(&get("SDRSCAN_WIDEBAND_PEAK_SCAN", "wideband_peak_scan")), true);
        let wideband_peak_observe_ms =
            parse_u32(&get("SDRSCAN_WIDEBAND_PEAK_OBSERVE_MS", "wideband_peak_observe_ms"), 500).clamp(100, 5000);
        let dsd_trunking = parse_bool(&val_str(&get("SDRSCAN_DSD_TRUNKING", "dsd_trunking")), true);
        let dsd_channel_map = val_str(&get("SDRSCAN_DSD_CHANNEL_MAP", "dsd_channel_map")).trim().to_string();
        let dsd_group_list = val_str(&get("SDRSCAN_DSD_GROUP_LIST", "dsd_group_list")).trim().to_string();
        let max_record_seconds = parse_u64(&get("SDRSCAN_MAX_RECORD_SECONDS", "max_record_seconds"), 300);
        let retention_hours = parse_u64(&get("SDRSCAN_RETENTION_HOURS", "retention_hours"), 72);
        let purge_interval_seconds = env::var("SDRSCAN_PURGE_INTERVAL")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(3600u64);
        let data_dir_val = val_str(&get("SDRSCAN_DATA", "data_dir"));
        let data_dir = if data_dir_val.trim().is_empty() {
            (base_dir.join("data")).canonicalize().unwrap_or_else(|_| base_dir.join("data"))
        } else {
            expand_path(data_dir_val.trim())
        };
        let audio_dir = data_dir.join("audio");
        let db_path = data_dir.join("sdrscan.sqlite3");
        let profile_path = data_dir.join("profile.json");
        let state_path = env::var("SDRSCAN_STATE")
            .map(PathBuf::from)
            .unwrap_or_else(|_| base_dir.join("state.json"));
        let last_tune_path = data_dir.join("last_tune.json");
        let iq_raw = val_str(&get("SDRSCAN_IQ_RECORDINGS_DIR", "iq_recordings_dir"));
        let iq_path = resolve_iq_dir(&data_dir, &iq_raw);
        let mut raw = raw;
        raw.insert("multi_overlap_percent".into(), json!(multi_overlap_percent));

        let cfg = Arc::new(Config {
            base_dir,
            config_path,
            data_dir,
            audio_dir,
            db_path,
            profile_path,
            state_path,
            last_tune_path,
            raw: Mutex::new(raw),
            iq_dir: Mutex::new(iq_path),
            record_filter_cache: Mutex::new(None),
            host,
            port,
            backend,
            rtl_tcp_host,
            rtl_tcp_port,
            rtl_tcp_endpoints,
            rtl_tcp_endpoints_file,
            rtl_tcp_exe,
            rtl_sample_rate,
            rtl_gain,
            auto_rtl_tcp,
            multi_overlap_percent,
            sdrplay_serial,
            sdrplay_sample_rate,
            sdrplay_ppm,
            fobos_serial,
            fobos_sample_rate,
            hackrf_serial,
            hackrf_sample_rate,
            b200_serial,
            b200_sample_rate,
            b200_antenna,
            b200_args,
            b200_wire_format,
            max_record_seconds,
            retention_hours,
            purge_interval_seconds,
            noise_gate: AtomicBool::new(noise_gate),
            wideband_scan_channels: AtomicU32::new(wideband_scan_channels),
            wideband_scan_dwell_ms: AtomicU32::new(wideband_scan_dwell_ms),
            wideband_peak_scan: AtomicBool::new(wideband_peak_scan),
            wideband_peak_observe_ms: AtomicU64::new(wideband_peak_observe_ms as u64),
            wideband_tile_percent: AtomicU64::new(wideband_tile_percent.to_bits()),
            wideband_nearest_peak: AtomicBool::new(wideband_nearest_peak),
            dsd_trunking,
            dsd_channel_map,
            dsd_group_list,
        });
        let _ = GLOBAL.set(cfg.clone());
        cfg
    }

    pub fn noise_gate(&self) -> bool {
        self.noise_gate.load(Ordering::Relaxed)
    }

    pub fn wideband_peak_scan(&self) -> bool {
        self.wideband_peak_scan.load(Ordering::Relaxed)
    }

    pub fn wideband_peak_observe_ms(&self) -> u64 {
        self.wideband_peak_observe_ms.load(Ordering::Relaxed)
    }

    pub fn wideband_tile_percent(&self) -> f64 {
        f64::from_bits(self.wideband_tile_percent.load(Ordering::Relaxed))
    }

    pub fn wideband_nearest_peak(&self) -> bool {
        self.wideband_nearest_peak.load(Ordering::Relaxed)
    }

    pub fn raw_value(&self, key: &str) -> Option<Value> {
        self.raw.lock().unwrap().get(key).cloned()
    }

    pub fn multi_overlap_fraction(&self) -> f64 {
        let raw = self
            .raw_value("multi_overlap_percent")
            .map(|v| parse_f64(&v, 25.0))
            .unwrap_or(self.multi_overlap_percent);
        raw.clamp(0.0, 50.0) / 100.0
    }

    pub fn receiver_settings(&self) -> ReceiverSettings {
        let raw = self.raw.lock().unwrap();
        let get = |k: &str| raw.get(k).cloned().unwrap_or(Value::Null);
        let mut fft = parse_u32(&get("spectrum_fft"), 1024) as usize;
        if fft < 128 || fft > 4096 || (fft & (fft - 1)) != 0 {
            fft = 1024;
        }
        let mut sample_rate = parse_u32(&get("sample_rate"), 0);
        if sample_rate != 0 && !(240_000..=64_000_000).contains(&sample_rate) {
            sample_rate = 0;
        }
        let mut bandwidth_by_mode = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("bandwidth_by_mode") {
            for (key, value) in map {
                let hz = parse_u32(value, 0);
                let k = key.trim().to_lowercase();
                if !k.is_empty() && (500..=250_000).contains(&hz) {
                    bandwidth_by_mode.insert(k, hz);
                }
            }
        }
        let avg = parse_u32(&get("spectrum_avg"), 2).clamp(1, 12) as i64;
        // v2 default is the raw PSD (flatten off) so the live panorama matches
        // saved IQ recordings; a legacy config without the marker may hold the
        // old default `true` and is migrated to raw once.  Explicit toggles
        // save the marker together with the value.
        let flatten_ver = parse_u32(&get("spectrum_flatten_ver"), 0);
        let flatten = flatten_ver >= 2
            && parse_bool(&val_str(&get("spectrum_flatten")), false);
        let spectrum_fps = normalize_spectrum_fps(Some(&get("spectrum_fps")));
        let filter_window = normalize_filter_window(&val_str(&get("channel_filter_window")));
        let filter_order = normalize_filter_order(Some(&get("channel_filter_order")));
        let filter_audio = parse_bool(&val_str(&get("filter_audio")), true);
        let mut device_roles = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("device_roles") {
            for (key, value) in map {
                let role = val_str(value).trim().to_lowercase();
                if !key.trim().is_empty() && ["both", "spectrum", "scan", "uvd"].contains(&role.as_str()) {
                    device_roles.insert(key.trim().to_string(), role);
                }
            }
        }
        let mut device_rates = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("device_rates") {
            for (key, value) in map {
                let hz = parse_u32(value, 0);
                if !key.trim().is_empty() && (240_000..=64_000_000).contains(&hz) {
                    device_rates.insert(key.trim().to_string(), hz);
                }
            }
        }
        let mut device_gains = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("device_gains") {
            for (key, value) in map {
                if key.trim().is_empty() {
                    continue;
                }
                match value {
                    Value::Null => {
                        device_gains.insert(key.trim().to_string(), None);
                    }
                    Value::String(s) if s.trim().is_empty() || s.trim().eq_ignore_ascii_case("auto") => {
                        device_gains.insert(key.trim().to_string(), None);
                    }
                    _ => {
                        if let Ok(db) = val_str(value).trim().replace(',', ".").parse::<f64>() {
                            if db.is_finite() && (0.0..=50.0).contains(&db) {
                                device_gains.insert(key.trim().to_string(), Some((db * 10.0).round() / 10.0));
                            }
                        }
                    }
                }
            }
        }
        let mut device_gain_profiles = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("device_gain_profiles") {
            for (key, value) in map {
                if !key.trim().is_empty() && value.is_object() {
                    device_gain_profiles.insert(key.trim().to_string(), value.clone());
                }
            }
        }
        let mut device_options = HashMap::new();
        if let Some(Value::Object(map)) = raw.get("device_options") {
            for (key, value) in map {
                if key.trim().is_empty() {
                    continue;
                }
                let Some(obj) = value.as_object() else { continue };
                let mut entry = Map::new();
                if let Some(v) = obj.get("ppm") {
                    let parsed = parse_f64(v, f64::NAN);
                    if parsed.is_finite() {
                        let ppm = parsed.round() as i64;
                        if (-1000..=1000).contains(&ppm) {
                            entry.insert("ppm".into(), json!(ppm));
                        }
                    }
                }
                for name in ["bias_tee", "offset_tuning", "digital_agc"] {
                    if let Some(v) = obj.get(name) {
                        let parsed = match v {
                            Value::Bool(b) => Some(*b),
                            Value::Number(n) => n.as_i64().map(|x| x != 0),
                            Value::String(s) => match s.trim().to_ascii_lowercase().as_str() {
                                "1" | "true" | "yes" | "on" => Some(true),
                                "0" | "false" | "no" | "off" | "" => Some(false),
                                _ => None,
                            },
                            _ => None,
                        };
                        if let Some(flag) = parsed {
                            entry.insert(name.into(), json!(flag));
                        }
                    }
                }
                if let Some(v) = obj.get("antenna") {
                    let antenna = val_str(v).trim().to_string();
                    if antenna == "TX/RX" || antenna == "RX2" {
                        entry.insert("antenna".into(), json!(antenna));
                    }
                }
                if let Some(v) = obj.get("direct_sampling") {
                    let parsed = parse_f64(v, f64::NAN);
                    if parsed.is_finite() {
                        let mode = parsed.round() as i64;
                        if (0..=2).contains(&mode) {
                            entry.insert("direct_sampling".into(), json!(mode));
                        }
                    }
                }
                if let Some(v) = obj.get("baseband_filter_hz") {
                    if v.is_null() {
                        entry.insert("baseband_filter_hz".into(), Value::Null);
                    } else {
                        let text = val_str(v).trim().to_ascii_lowercase();
                        if text.is_empty() || text == "auto" || text == "0" {
                            entry.insert("baseband_filter_hz".into(), Value::Null);
                        } else {
                            let parsed = parse_f64(v, f64::NAN);
                            if parsed.is_finite() {
                                let hz = parsed.round() as i64;
                                if (100_000..=64_000_000).contains(&hz) {
                                    entry.insert("baseband_filter_hz".into(), json!(hz));
                                }
                            }
                        }
                    }
                }
                if let Some(v) = obj.get("wire_format") {
                    let wire = val_str(v).trim().to_ascii_lowercase();
                    if matches!(wire.as_str(), "sc16" | "sc12" | "sc8") {
                        entry.insert("wire_format".into(), json!(wire));
                    }
                }
                for (name, allowed) in [
                    ("clock_source", ["internal", "external"]),
                    ("time_source", ["internal", "external"]),
                ] {
                    if let Some(v) = obj.get(name) {
                        let text = val_str(v).trim().to_ascii_lowercase();
                        if allowed.contains(&text.as_str()) {
                            entry.insert(name.into(), json!(text));
                        }
                    }
                }
                if let Some(v) = obj.get("master_clock_rate") {
                    if v.is_null()
                        || v.as_str()
                            .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                            .unwrap_or(false)
                        || v.as_f64().map(|n| n == 0.0).unwrap_or(false)
                    {
                        entry.insert("master_clock_rate".into(), Value::Null);
                    } else if let Some(num) = parse_f64(v, f64::NAN).is_finite().then(|| parse_f64(v, 0.0).round() as i64) {
                        if (5_000_000..=56_000_000).contains(&num) {
                            entry.insert("master_clock_rate".into(), json!(num));
                        }
                    }
                }
                for (name, lo, hi) in [
                    ("num_recv_frames", 1i64, 4096i64),
                    ("recv_frame_size", 512i64, 32768i64),
                ] {
                    if let Some(v) = obj.get(name) {
                        if v.is_null()
                            || v.as_str()
                                .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                                .unwrap_or(false)
                        {
                            entry.insert(name.into(), Value::Null);
                        } else {
                            let parsed = match v {
                                Value::Number(n) => n.as_f64(),
                                Value::String(s) => s.trim().replace(',', ".").parse::<f64>().ok(),
                                _ => None,
                            };
                            if let Some(parsed) = parsed.filter(|n| n.is_finite()) {
                                let num = parsed.round() as i64;
                                if (lo..=hi).contains(&num) {
                                    entry.insert(name.into(), json!(num));
                                }
                            }
                        }
                    }
                }
                if !entry.is_empty() {
                    device_options.insert(key.trim().to_string(), Value::Object(entry));
                }
            }
        }
        ReceiverSettings {
            fft,
            sample_rate,
            bandwidth_by_mode,
            avg,
            flatten,
            spectrum_fps,
            filter_window,
            filter_order,
            filter_audio,
            device_roles,
            device_rates,
            device_gains,
            device_gain_profiles,
            device_options,
        }
    }

    /// Persist a patch into config.json and the in-memory map.
    pub fn save_receiver_settings(&self, patch: &Map<String, Value>) {
        if patch.is_empty() {
            return;
        }
        let mut data: Map<String, Value> = Map::new();
        if let Ok(text) = fs::read_to_string(&self.config_path) {
            if let Ok(Value::Object(raw)) = serde_json::from_str::<Value>(&text) {
                data = raw;
            }
        }
        if let Some(Value::String(s)) = patch.get("data_dir").or_else(|| patch.get("iq_recordings_dir")) {
            let _ = s;
        }
        for (k, v) in patch {
            data.insert(k.clone(), v.clone());
        }
        {
            let mut raw = self.raw.lock().unwrap();
            for (k, v) in patch {
                raw.insert(k.clone(), v.clone());
            }
        }
        match serde_json::to_string_pretty(&Value::Object(data)) {
            Ok(text) => {
                if let Err(e) = atomic_write(&self.config_path, &format!("{text}\n")) {
                    eprintln!("[config] cannot save receiver settings to {}: {e}", self.config_path.display());
                }
            }
            Err(e) => eprintln!("[config] cannot serialize receiver settings: {e}"),
        }
        if let Some(v) = patch.get("noise_gate") {
            let b = parse_bool(&val_str(v), self.noise_gate());
            self.noise_gate.store(b, Ordering::Relaxed);
        }
        if let Some(v) = patch.get("wideband_tile_percent") {
            let pct = normalize_tile_percent(parse_f64(v, 0.0));
            self.wideband_tile_percent.store(pct.to_bits(), Ordering::Relaxed);
        }
        if let Some(v) = patch.get("wideband_nearest_peak") {
            let b = parse_bool(&val_str(v), self.wideband_nearest_peak());
            self.wideband_nearest_peak.store(b, Ordering::Relaxed);
        }
    }

    pub fn save_gain(&self, db: Option<f64>) {
        let mut patch = Map::new();
        patch.insert(
            "rtl_gain".into(),
            match db {
                Some(v) => json!(((v * 10.0).round() / 10.0)),
                None => Value::String("auto".into()),
            },
        );
        self.save_receiver_settings(&patch);
    }

    pub fn record_filter(&self) -> RecordFilter {
        let mut cache = self.record_filter_cache.lock().unwrap();
        if let Some(f) = cache.as_ref() {
            return f.clone();
        }
        let raw_val = self.raw.lock().unwrap().get("record_filter").cloned();
        let norm = normalize_record_filter(raw_val.as_ref(), None);
        *cache = Some(norm.clone());
        norm
    }

    pub fn save_record_filter(&self, patch: &Value) -> Result<RecordFilter, String> {
        let Value::Object(_) = patch else {
            return Err("record_filter must be an object".into());
        };
        let base = self.record_filter();
        let merged = normalize_record_filter(Some(patch), Some(&base));
        let mut p = Map::new();
        p.insert(
            "record_filter".into(),
            serde_json::to_value(&merged).map_err(|e| e.to_string())?,
        );
        self.save_receiver_settings(&p);
        *self.record_filter_cache.lock().unwrap() = Some(merged.clone());
        Ok(merged)
    }

    pub fn record_filter_builtins(&self) -> Value {
        builtin_record_filters()
    }

    pub fn record_filter_presets(&self) -> Map<String, Value> {
        let mut out = Map::new();
        let raw = self.raw.lock().unwrap().get("record_filter_presets").cloned();
        if let Some(Value::Object(map)) = raw {
            for (name, value) in map {
                let key: String = name.trim().chars().take(40).collect();
                if key.is_empty() || !value.is_object() {
                    continue;
                }
                let norm = normalize_record_filter(Some(&value), None);
                out.insert(key, serde_json::to_value(norm).unwrap_or(Value::Null));
            }
        }
        out
    }

    pub fn save_record_filter_preset(&self, name: &str, patch: &Value) -> Result<Map<String, Value>, String> {
        let key: String = name.trim().chars().take(40).collect();
        if key.is_empty() {
            return Err("preset name is empty".into());
        }
        let mut presets = self.record_filter_presets();
        let norm = normalize_record_filter(Some(patch), None);
        presets.insert(key, serde_json::to_value(norm).map_err(|e| e.to_string())?);
        let mut p = Map::new();
        p.insert("record_filter_presets".into(), Value::Object(presets.clone()));
        self.save_receiver_settings(&p);
        Ok(presets)
    }

    pub fn delete_record_filter_preset(&self, name: &str) -> Map<String, Value> {
        let key: String = name.trim().chars().take(40).collect();
        let mut presets = self.record_filter_presets();
        if presets.remove(&key).is_some() {
            let mut p = Map::new();
            p.insert("record_filter_presets".into(), Value::Object(presets.clone()));
            self.save_receiver_settings(&p);
        }
        presets
    }

    pub fn iq_recordings_dir(&self) -> PathBuf {
        self.iq_dir.lock().unwrap().clone()
    }

    pub fn save_iq_recordings_dir(&self, value: &str) -> Result<PathBuf, String> {
        let text = value.trim();
        if text.chars().count() > 500 {
            return Err("задовгий шлях до теки IQ-записів".into());
        }
        let path = resolve_iq_dir(&self.data_dir, text);
        fs::create_dir_all(&path).map_err(|e| e.to_string())?;
        let mut p = Map::new();
        p.insert("iq_recordings_dir".into(), Value::String(text.to_string()));
        self.save_receiver_settings(&p);
        *self.iq_dir.lock().unwrap() = path.clone();
        Ok(path)
    }

    pub fn save_last_tune(&self, lo: u64, offset: f64, mode: &str) {
        let payload = json!({"lo": lo as i64, "offset": offset, "mode": mode});
        let write = || -> std::io::Result<()> {
            if let Some(parent) = self.last_tune_path.parent() {
                fs::create_dir_all(parent)?;
            }
            let tmp = self.last_tune_path.with_extension("tmp");
            fs::write(&tmp, serde_json::to_string(&payload).unwrap_or_default())?;
            fs::rename(&tmp, &self.last_tune_path).or_else(|_| {
                let _ = fs::remove_file(&self.last_tune_path);
                fs::rename(&tmp, &self.last_tune_path)
            })
        };
        if let Err(e) = write() {
            eprintln!("[config] cannot save last tune to {}: {e}", self.last_tune_path.display());
        }
    }

    pub fn load_last_tune(&self) -> Option<LastTune> {
        const DEFAULT_LAST: LastTune = LastTune { lo: 103_900_000, offset: 0.0, mode: String::new() };
        if !self.last_tune_path.exists() {
            return Some(LastTune { mode: "wfm".into(), ..DEFAULT_LAST });
        }
        let Ok(text) = fs::read_to_string(&self.last_tune_path) else {
            return Some(LastTune { mode: "wfm".into(), ..DEFAULT_LAST });
        };
        let Ok(Value::Object(raw)) = serde_json::from_str::<Value>(&text) else {
            return None;
        };
        let lo = raw.get("lo").map(|v| parse_u64(v, 0)).unwrap_or(0);
        if lo == 0 {
            return None;
        }
        let offset = raw.get("offset").map(|v| parse_f64(v, 0.0)).unwrap_or(0.0);
        let mode = raw.get("mode").map(val_str).unwrap_or_else(|| "nfm".into());
        Some(LastTune { lo, offset, mode })
    }

    pub fn clear_last_tune(&self) {
        let _ = fs::create_dir_all(self.last_tune_path.parent().unwrap_or(Path::new(".")));
        let _ = fs::write(&self.last_tune_path, "{\"lo\": 0, \"offset\": 0.0, \"mode\": \"wfm\"}");
    }
}

#[derive(Clone, Debug)]
pub struct MockSettings {
    pub folder: String,
    pub stations: u32,
    pub modulation: String,
    pub snr_db: f64,
    pub seed: u64,
    pub subdirs: bool,
    pub hop: bool,
}

impl Default for MockSettings {
    fn default() -> Self {
        Self {
            folder: String::new(),
            stations: 4,
            modulation: "random".into(),
            snr_db: 22.0,
            seed: 0,
            subdirs: true,
            hop: false,
        }
    }
}

impl Config {
    pub fn mock_settings(&self) -> MockSettings {
        let raw = self.raw.lock().unwrap_or_else(|e| e.into_inner());
        let get = |k: &str| raw.get(k).cloned().unwrap_or(Value::Null);
        let folder = val_str(&get("mock_folder")).trim().to_string();
        let stations = parse_u32(&get("mock_stations"), 4).clamp(1, 12);
        let modulation = {
            let m = val_str(&get("mock_modulation")).trim().to_lowercase();
            if ["random", "am", "nfm", "wfm", "usb", "lsb"].contains(&m.as_str()) {
                m
            } else {
                "random".into()
            }
        };
        let mut snr_db = parse_f64(&get("mock_snr_db"), 22.0);
        if !snr_db.is_finite() || snr_db <= 0.0 {
            snr_db = 22.0;
        }
        let snr_db = ((snr_db.clamp(5.0, 50.0)) * 10.0).round() / 10.0;
        let seed = parse_u64(&get("mock_seed"), 0).min(999_999);
        let subdirs = parse_bool(&val_str(&get("mock_subdirs")), true);
        let hop = false; // stations always play simultaneously
        MockSettings { folder, stations, modulation, snr_db, seed, subdirs, hop }
    }

    pub fn save_mock_settings(&self, patch: &Map<String, Value>) -> Result<MockSettings, String> {
        let mut current = self.mock_settings();
        if let Some(v) = patch.get("folder") {
            let folder = val_str(v).trim().to_string();
            if folder.len() > 1000 {
                return Err("задовгий шлях до теки WAV".into());
            }
            current.folder = folder;
        }
        if let Some(v) = patch.get("stations") {
            let n = parse_f64(v, f64::NAN);
            if !n.is_finite() {
                return Err("кількість станцій: ціле 1..12".into());
            }
            current.stations = (n.round() as i64).clamp(1, 12) as u32;
        }
        if let Some(v) = patch.get("modulation") {
            let m = val_str(v).trim().to_lowercase();
            if !["random", "am", "nfm", "wfm", "usb", "lsb"].contains(&m.as_str()) {
                return Err("модуляція: random, am, nfm, wfm, usb, lsb".into());
            }
            current.modulation = m;
        }
        if let Some(v) = patch.get("snr_db") {
            let snr = parse_f64(v, f64::NAN);
            if !snr.is_finite() || snr <= 0.0 {
                return Err("SNR: число 5..50 дБ".into());
            }
            current.snr_db = ((snr.clamp(5.0, 50.0)) * 10.0).round() / 10.0;
        }
        if let Some(v) = patch.get("seed") {
            let seed = parse_f64(v, 0.0);
            if !seed.is_finite() {
                return Err("seed: ціле 0..999999".into());
            }
            current.seed = (seed.round() as i64).clamp(0, 999_999) as u64;
        }
        if let Some(v) = patch.get("subdirs") {
            current.subdirs = parse_bool(&val_str(v), true);
        }
        current.hop = false;
        let mut updates = Map::new();
        updates.insert("mock_folder".into(), json!(current.folder));
        updates.insert("mock_stations".into(), json!(current.stations));
        updates.insert("mock_modulation".into(), json!(current.modulation));
        updates.insert("mock_snr_db".into(), json!(current.snr_db));
        updates.insert("mock_seed".into(), json!(current.seed));
        updates.insert("mock_subdirs".into(), json!(current.subdirs));
        updates.insert("mock_hop".into(), json!(current.hop));
        self.save_receiver_settings(&updates);
        Ok(current)
    }
}

/// 0 = legacy auto (84 % of span capped at 16.8 MHz); otherwise 5..=100 % of span.
pub fn normalize_tile_percent(raw: f64) -> f64 {
    if !raw.is_finite() || raw < 5.0 {
        return 0.0;
    }
    (raw.min(100.0) * 10.0).round() / 10.0
}

fn expand_path(text: &str) -> PathBuf {
    let t = text.trim();
    let p = if let Some(rest) = t.strip_prefix("~/") {
        env::var("HOME").map(|h| PathBuf::from(h).join(rest)).unwrap_or_else(|_| PathBuf::from(t))
    } else {
        PathBuf::from(t)
    };
    // absolute-ish? resolve relative paths against current dir, mirroring Path.expanduser().resolve()
    if p.is_absolute() {
        p
    } else {
        env::current_dir().map(|c| c.join(&p)).unwrap_or(p)
    }
}

fn resolve_iq_dir(data_dir: &Path, raw: &str) -> PathBuf {
    let text = raw.trim();
    if text.is_empty() {
        return data_dir.join("iq_recordings");
    }
    let p = expand_path(text);
    if p.is_absolute() {
        p
    } else {
        data_dir.join(p)
    }
}

pub fn lan_address() -> Option<String> {
    let sock = UdpSocket::bind("0.0.0.0:0").ok()?;
    sock.connect("8.8.8.8:80").ok()?;
    sock.local_addr().ok().map(|a| a.ip().to_string())
}
