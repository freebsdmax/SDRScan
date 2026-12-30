// SPDX-License-Identifier: GPL-3.0-or-later
//! Abstract SDR device interface (port of tuners/base.py).
use crate::models::SdrInfo;
use async_trait::async_trait;
use serde_json::{json, Value};
use std::sync::Arc;
use std::time::Duration;

pub const SPECTRUM_BINS: usize = 1024;
pub const SPECTRUM_LO_DB: f64 = -10.0;
pub const SPECTRUM_HI_DB: f64 = 30.0;
pub const DIGITAL_MODES: [&str; 4] = ["p25", "dmr", "nxdn", "nxdn96"];

pub fn is_digital(mode: &str) -> bool {
    DIGITAL_MODES.contains(&mode)
}

pub fn default_bandwidth(mode: &str) -> u32 {
    match mode {
        "nfm" => 12_500,
        "am" => 9_000,
        "usb" | "lsb" => 3_000,
        "wfm" => 200_000,
        "p25" | "dmr" | "nxdn96" => 12_500,
        "nxdn" => 8_000,
        _ => 12_500,
    }
}

#[derive(Clone, Default)]
pub struct AudioChunk {
    pub pcm: Vec<u8>,
    pub rssi: f64,
    pub ts: f64,
    pub spectrum: Option<Vec<u8>>,
    pub spectrum_bins: usize,
    pub spectrum_span_hz: f64,
    pub noise_db: Option<f64>,
    pub digital_pcm: Option<Vec<u8>>,
    pub digital_mode: Option<String>,
    pub iq_cu8: Option<Vec<u8>>,
    pub raw_iq: Option<std::sync::Arc<Vec<num_complex::Complex32>>>,
    pub raw_iq_scale: f64,
    pub psd_db: Option<Vec<f32>>,
    pub psd_span_hz: f64,
}

/// Latest stitched panorama frame produced by a multi-receiver device.
#[derive(Clone, Debug, Default)]
pub struct PanoramaFrame {
    pub data: Vec<u8>,
    pub bins: usize,
    pub span_hz: f64,
    pub freq: u64,
    pub tuned: u64,
    pub offset: f64,
    pub mode: String,
}

/// One receiver slot that may feed the wideband multi-channel scanner.
#[derive(Clone)]
pub struct WidebandSlotEntry {
    pub source: Arc<dyn SdrDevice>,
    pub slot_key: Option<usize>,
    pub active: bool,
    pub connected: bool,
    pub role: String,
    pub order: usize,
}

/// Separate gain stages exposed by HackRF/Fobos (LNA+VGA+RF amp) and
/// single-stage receivers such as USRP B200mini (RX gain only).
#[derive(Clone, Debug)]
pub struct GainProfile {
    pub lna_db: f64,
    pub vga_db: f64,
    pub amp: bool,
    pub lna_choices: Vec<f64>,
    pub vga_min: f64,
    pub vga_max: f64,
    pub vga_step: f64,
    pub vga_supported: bool,
    pub amp_supported: bool,
}

impl GainProfile {
    pub fn to_json(&self) -> Value {
        serde_json::json!({
            "lna_db": (self.lna_db * 10.0).round() / 10.0,
            "vga_db": (self.vga_db * 10.0).round() / 10.0,
            "amp": self.amp,
            "lna_choices": self.lna_choices,
            "vga_min": self.vga_min,
            "vga_max": self.vga_max,
            "vga_step": self.vga_step,
            "vga_supported": self.vga_supported,
            "amp_supported": self.amp_supported,
        })
    }
}

pub fn parse_option_bool(value: &Value) -> Option<bool> {
    match value {
        Value::Bool(b) => Some(*b),
        Value::Number(n) => n.as_i64().map(|x| x != 0),
        Value::String(s) => match s.trim().to_ascii_lowercase().as_str() {
            "1" | "true" | "yes" | "on" => Some(true),
            "0" | "false" | "no" | "off" | "" => Some(false),
            _ => None,
        },
        _ => None,
    }
}

pub fn parse_option_i64(value: &Value, lo: i64, hi: i64) -> Option<i64> {
    if value.is_null() || value.is_boolean() {
        return None;
    }
    let parsed = match value {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().replace(',', ".").parse::<f64>().ok(),
        _ => None,
    }?;
    if !parsed.is_finite() {
        return None;
    }
    let value = parsed.round() as i64;
    if value < lo || value > hi {
        None
    } else {
        Some(value)
    }
}

pub fn now_ts() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[async_trait]
pub trait SdrDevice: Send + Sync {
    fn info(&self) -> SdrInfo;
    fn sample_rate(&self) -> u32 {
        self.info().sample_rate as u32
    }
    async fn open(&self) -> Result<(), String>;
    async fn close(&self) -> Result<(), String>;
    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String>;
    async fn read(&self) -> Result<AudioChunk, String>;
    async fn skip(&self) -> Result<(), String> {
        tokio::time::sleep(Duration::from_millis(100)).await;
        Ok(())
    }
    async fn drain(&self) -> Result<usize, String> {
        Ok(0)
    }
    fn set_spectrum_bins(&self, _bins: usize) {}
    fn set_waterfall_config(&self, _avg: Option<u32>, _flatten: Option<bool>) {}
    fn set_spectrum_fps(&self, _fps: &str) {}
    fn set_channel_filter(&self, _window: Option<&str>, _order: Option<i64>, _audio: Option<bool>) {}
    fn set_bandwidth(&self, _hz: Option<u32>) {}
    fn set_offset(&self, _hz: i64) -> bool {
        false
    }
    async fn set_gain(&self, _db: Option<f64>) -> bool {
        false
    }
    /// Current separate gain stages for drivers that expose LNA/VGA/AMP.
    fn gain_profile(&self) -> Option<GainProfile> {
        None
    }
    async fn set_gain_profile(
        &self,
        _lna_db: Option<f64>,
        _vga_db: Option<f64>,
        _amp: Option<bool>,
    ) -> bool {
        false
    }
    /// Route a per-device gain profile request (MultiDevice overrides by id).
    async fn set_device_gain_profile(
        &self,
        id: Option<&str>,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        if let Some(id) = id {
            if !id.trim().is_empty() && id != self.info().id {
                return false;
            }
        }
        self.set_gain_profile(lna_db, vga_db, amp).await
    }
    /// Extra hardware controls (bias tee, filters, PPM, ...) for /api/sdrs.
    fn hardware_options(&self) -> Option<Value> {
        None
    }
    async fn set_hardware_option(&self, _key: &str, _value: &Value) -> bool {
        false
    }
    /// Route a per-device hardware option request (MultiDevice overrides by id).
    async fn set_device_option(
        &self,
        id: Option<&str>,
        key: &str,
        value: &Value,
    ) -> bool {
        if let Some(id) = id {
            if !id.trim().is_empty() && id != self.info().id {
                return false;
            }
        }
        self.set_hardware_option(key, value).await
    }
    async fn set_sample_rate(&self, _hz: u32) -> bool {
        false
    }
    fn set_iq_recording_enabled(&self, _enabled: bool) {}
    /// Full RF gain range (dB) of this receiver for shared gain controls.
    fn gain_max_db(&self) -> f64 {
        50.0
    }
    /// Live IQ device list (multi-SDR overrides with connected panorama slots).
    fn iq_record_devices(&self) -> Vec<Value> {
        if !self.iq_capable() {
            return Vec::new();
        }
        let info = self.info();
        vec![json!({
            "id": info.id,
            "name": if info.name.is_empty() { info.id.clone() } else { info.name.clone() },
            "driver": info.driver,
            "sample_rate": self.sample_rate() as f64,
            "center_hz": 0.0,
        })]
    }
    /// Enable raw IQ for one selected receiver (default: single device).
    fn set_iq_recording_selected(&self, enabled: bool, _device_id: Option<&str>) {
        self.set_iq_recording_enabled(enabled);
    }
    /// Enable raw IQ for several selected receivers (default: first id).
    fn set_iq_recording_selected_many(&self, enabled: bool, device_ids: &[String]) {
        self.set_iq_recording_selected(enabled, device_ids.first().map(|s| s.as_str()));
    }
    /// True when raw IQ chunks arrive through `iq_tap_chunk` (MultiDevice).
    fn iq_tap_available(&self) -> bool {
        false
    }
    async fn iq_tap_chunk(&self) -> Option<Vec<u8>> {
        None
    }
    /// Receiver-tagged raw IQ tap (MultiDevice): `(device_id, cu8 bytes)`.
    async fn iq_tap_tagged_chunk(&self) -> Option<(String, Vec<u8>)> {
        self.iq_tap_chunk().await.map(|raw| (String::new(), raw))
    }
    /// Non-blocking drain of already queued tap chunks (used when stopping a
    /// recording so data captured before Stop is not discarded).
    fn try_iq_tap_chunk(&self) -> Option<(String, Vec<u8>)> {
        None
    }
    fn last_error(&self) -> String {
        String::new()
    }
    fn notify_failure(&self) {}
    async fn set_multi_overlap(&self, _percent: f64) -> bool {
        false
    }
    fn describe_devices(&self) -> Option<Vec<Value>> {
        None
    }
    /// Some(true/false) when the device handled the request, None when unsupported.
    async fn apply_device_config(
        &self,
        _id: Option<&str>,
        _role: Option<&str>,
        _sample_rate: Option<u32>,
    ) -> Option<bool> {
        None
    }
    fn analyze_iq_file(&self, _args: &Value) -> Option<Value> {
        None
    }

    // -- multi-receiver hooks (default no-ops for single devices) ----------
    fn is_multi(&self) -> bool {
        false
    }
    /// "full" | "spectrum" | "skip": how much DSP a receiver runs.
    fn set_compute_mode(&self, _mode: &str) {}
    fn set_wideband_iq_enabled(&self, _enabled: bool) {}
    /// Scale of `AudioChunk.raw_iq` samples relative to normalized +-1 IQ
    /// (used by the wideband virtual channels' demodulator).
    fn input_iq_scale(&self) -> f64 {
        1.0
    }
    /// MultiDevice slot list for wideband sharding (None for single devices).
    fn wideband_slot_entries(&self) -> Option<Vec<WidebandSlotEntry>> {
        None
    }
    /// Create a MultiScanSlotView for one slot key of a MultiDevice.
    fn wideband_slot_view(&self, _key: usize) -> Option<Arc<dyn SdrDevice>> {
        None
    }
    /// Raw receiver behind a MultiScanSlotView facade.
    fn wideband_raw_source(&self) -> Option<Arc<dyn SdrDevice>> {
        None
    }
    /// Snap a desired sample rate to one accepted by the hardware.
    fn normalize_sample_rate(&self, hz: u32) -> u32 {
        hz
    }
    /// Route tune/read/bandwidth to the scanner receiver(s) while the
    /// panorama keeps running on its own receiver group.
    fn set_scanning(&self, _active: bool) {}
    /// Per-receiver raw-IQ/spectrum-only mode. Returns true when handled.
    fn set_scan_spectrum_only(&self, _active: bool) -> bool {
        false
    }
    fn spectrum_source_separate(&self) -> bool {
        false
    }
    fn listen_stream_separate(&self) -> bool {
        false
    }
    async fn listen_read(&self) -> Result<Option<AudioChunk>, String> {
        Ok(None)
    }
    fn panorama_frame(&self) -> Option<PanoramaFrame> {
        None
    }
    fn panorama_slices(&self) -> Vec<Value> {
        Vec::new()
    }
    fn span_choices(&self) -> Vec<Value> {
        Vec::new()
    }
    fn extra_scan_views(&self) -> Vec<Arc<dyn SdrDevice>> {
        Vec::new()
    }
    fn iq_capable(&self) -> bool {
        let driver = self.info().driver.to_lowercase();
        matches!(driver.as_str(), "rtltcp" | "rtlsdr" | "sdrplay" | "fobos" | "hackrf" | "b200")
    }
    fn sample_rate_limit(&self) -> u32 {
        let info = self.info();
        info.max_sample_rate.max(3_200_000).min(u32::MAX as u64) as u32
    }
    fn base_sample_rate(&self) -> u32 {
        self.info().sample_rate as u32
    }
    fn uvd_snapshot(&self) -> Option<Value> {
        None
    }
    /// Hook for the UVD decoder to push `{"type": "uvd", ...}` updates.
    fn set_uvd_publisher(&self, _publisher: Arc<dyn Fn(Value) + Send + Sync>) {}
    /// Legacy rtl_tcp endpoint key ("host:port") when this device is a
    /// network RTL-SDR receiver; used by the Android endpoint watcher.
    fn rtl_endpoint(&self) -> Option<String> {
        None
    }
    fn mock_status(&self) -> Option<serde_json::Value> {
        None
    }
    fn apply_mock_settings(&self, _settings: crate::config::MockSettings) -> Option<serde_json::Value> {
        None
    }
    fn reshuffle_mock(&self) -> Option<serde_json::Value> {
        None
    }
}
