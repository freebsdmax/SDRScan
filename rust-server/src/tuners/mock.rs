// SPDX-License-Identifier: GPL-3.0-or-later
//! Configurable RF emulator for development without hardware (port of tuners/mock.py).
//!
//! WAV files from a configured folder are modulated onto virtual carriers in the
//! currently visible span and fed through the same DSP pipeline as real SDRs.
use super::base::{AudioChunk, SdrDevice};
use super::rtltcp::Dsp;
use crate::config::{self, MockSettings};
use crate::models::SdrInfo;
use async_trait::async_trait;
use num_complex::Complex32;
use rand::rngs::StdRng;
use rand::seq::SliceRandom;
use rand::{Rng, SeedableRng};
use rustfft::FftPlanner;
use serde_json::{json, Value};
use std::f64::consts::PI;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const AUDIO_SR: f64 = 16000.0;
const CHUNK_SECONDS: f64 = 0.032;
const MIN_RATE: u32 = 240_000;
const MAX_RATE: u32 = 3_200_000;
const DEFAULT_RATE: u32 = 240_000;

struct WavData {
    name: String,
    path: String,
    audio: Arc<Vec<f32>>,
}

struct Station {
    name: String,
    path: String,
    freq: u64,
    mode: String,
    snr_db: f64,
    audio: Arc<Vec<f32>>,
    pos: f64,
    phase: f64,
    carrier_phase: f64,
}

struct Inner {
    info: Mutex<SdrInfo>,
    settings: Mutex<MockSettings>,
    files: Mutex<Vec<WavData>>,
    stations: Mutex<Vec<Station>>,
    freq: Mutex<u64>,
    window_center: Mutex<u64>,
    sample_rate: AtomicU64,
    layout_counter: AtomicU64,
    dsp: Arc<Mutex<Dsp>>,
}

fn load_wav(path: &Path) -> Option<Arc<Vec<f32>>> {
    let data = std::fs::read(path).ok()?;
    if data.len() < 44 || &data[0..4] != b"RIFF" || &data[8..12] != b"WAVE" {
        return None;
    }
    let mut pos = 12usize;
    let mut channels = 1usize;
    let mut sample_rate = 16000u32;
    let mut bits = 16u16;
    let mut data_slice: Option<&[u8]> = None;
    while pos + 8 <= data.len() {
        let id = &data[pos..pos + 4];
        let size = u32::from_le_bytes([data[pos + 4], data[pos + 5], data[pos + 6], data[pos + 7]]) as usize;
        let body_start = pos + 8;
        let body_end = (body_start + size).min(data.len());
        let body = &data[body_start..body_end];
        if id == b"fmt " && body.len() >= 16 {
            channels = u16::from_le_bytes([body[2], body[3]]) as usize;
            sample_rate = u32::from_le_bytes([body[4], body[5], body[6], body[7]]);
            bits = u16::from_le_bytes([body[14], body[15]]);
        } else if id == b"data" {
            data_slice = Some(body);
            break;
        }
        pos = body_end + (size & 1);
    }
    let raw = data_slice?;
    if channels == 0 || sample_rate == 0 {
        return None;
    }
    let bytes_per = (bits as usize) / 8;
    if bytes_per == 0 {
        return None;
    }
    let frame_bytes = bytes_per * channels;
    if frame_bytes == 0 {
        return None;
    }
    let frames_raw = raw.len() / frame_bytes;
    let max_frames = (sample_rate as usize).saturating_mul(120);
    let frames = frames_raw.min(max_frames);
    let mut mono: Vec<f32> = Vec::with_capacity(frames);
    for i in 0..frames {
        let base = i * frame_bytes;
        let mut sum = 0.0f32;
        for c in 0..channels {
            let off = base + c * bytes_per;
            let v = match bits {
                8 => (raw[off] as f32 - 128.0) / 128.0,
                16 => i16::from_le_bytes([raw[off], raw[off + 1]]) as f32 / 32768.0,
                24 => {
                    let u = (raw[off] as i32)
                        | ((raw[off + 1] as i32) << 8)
                        | ((raw[off + 2] as i32) << 16);
                    let s = if u & 0x80_0000 != 0 { u - 0x100_0000 } else { u };
                    s as f32 / 8_388_608.0
                }
                32 => i32::from_le_bytes([raw[off], raw[off + 1], raw[off + 2], raw[off + 3]]) as f32 / 2_147_483_648.0,
                _ => return None,
            };
            sum += v;
        }
        mono.push(sum / channels as f32);
    }
    if mono.len() < 16 {
        return None;
    }
    // Resample to 16 kHz with linear interpolation.
    let out_len = ((mono.len() as f64) * AUDIO_SR / sample_rate as f64).round().max(16.0) as usize;
    let mut out = Vec::with_capacity(out_len);
    let ratio = (mono.len() as f64) / out_len as f64;
    for i in 0..out_len {
        let p = i as f64 * ratio;
        let lo = p.floor() as usize % mono.len();
        let hi = (lo + 1) % mono.len();
        let frac = (p - p.floor()) as f32;
        out.push(mono[lo] * (1.0 - frac) + mono[hi] * frac);
    }
    let mean = out.iter().sum::<f32>() / out.len() as f32;
    for v in out.iter_mut() {
        *v -= mean;
    }
    let peak = out.iter().map(|v| v.abs()).fold(0.0f32, f32::max);
    if peak > 1e-6 {
        let scale = 0.9 / peak;
        for v in out.iter_mut() {
            *v *= scale;
        }
    }
    Some(Arc::new(out))
}

fn synthetic_tone(freq: f64) -> Arc<Vec<f32>> {
    let n = (AUDIO_SR * 2.0) as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let t = i as f64 / AUDIO_SR;
        out.push((0.55 * (2.0 * PI * freq * t).sin()) as f32);
    }
    Arc::new(out)
}

fn scan_wavs(folder: &str, subdirs: bool) -> Vec<(String, String, Arc<Vec<f32>>)> {
    let text = folder.trim();
    if text.is_empty() {
        return Vec::new();
    }
    let root = PathBuf::from(text);
    if !root.is_dir() {
        return Vec::new();
    }
    let mut paths: Vec<PathBuf> = Vec::new();
    let mut stack = vec![root];
    while let Some(dir) = stack.pop() {
        let Ok(rd) = std::fs::read_dir(&dir) else { continue };
        for entry in rd.flatten() {
            let p = entry.path();
            if p.is_dir() {
                if subdirs {
                    stack.push(p);
                }
            } else if p.extension().map(|e| e.to_string_lossy().eq_ignore_ascii_case("wav")).unwrap_or(false) {
                paths.push(p);
            }
        }
    }
    paths.sort_by_key(|p| p.to_string_lossy().to_lowercase());
    let mut out = Vec::new();
    for p in paths {
        if let Some(audio) = load_wav(&p) {
            let name = p.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
            out.push((name, p.to_string_lossy().to_string(), audio));
        }
    }
    out
}

impl Inner {
    fn apply_settings(&self, settings: MockSettings) {
        let files = scan_wavs(&settings.folder, settings.subdirs);
        *self.settings.lock().unwrap_or_else(|e| e.into_inner()) = settings.clone();
        *self.files.lock().unwrap_or_else(|e| e.into_inner()) = files
            .into_iter()
            .map(|(name, path, audio)| WavData { name, path, audio })
            .collect();
        self.layout_stations(true);
        let count = self.stations.lock().unwrap_or_else(|e| e.into_inner()).len();
        eprintln!(
            "[tuners] mock emulator: folder={} files={} stations={} mode={} snr={:.1}",
            if settings.folder.trim().is_empty() { "—" } else { settings.folder.trim() },
            self.files.lock().unwrap_or_else(|e| e.into_inner()).len(),
            count,
            settings.modulation,
            settings.snr_db
        );
    }

    fn layout_stations(&self, force: bool) {
        let cfg = self.settings.lock().unwrap_or_else(|e| e.into_inner()).clone();
        if force && cfg.seed > 0 {
            self.layout_counter.fetch_add(1, Ordering::SeqCst);
        }
        let counter = self.layout_counter.load(Ordering::SeqCst);
        let seed_val = if cfg.seed > 0 {
            cfg.seed.wrapping_add(counter.wrapping_mul(7919))
        } else {
            SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as u64).unwrap_or(1)
        };
        let mut rng = StdRng::seed_from_u64(seed_val);
        let count = cfg.stations.clamp(1, 12) as usize;
        let span = self.sample_rate.load(Ordering::Relaxed) as f64;
        let center = *self.window_center.lock().unwrap_or_else(|e| e.into_inner());
        let mut slots: Vec<f64> = if count == 1 {
            vec![0.0]
        } else {
            let width = 0.80 / count as f64;
            (0..count)
                .map(|i| {
                    let base = -0.40 + width * (i as f64 + 0.5);
                    base + rng.gen_range(-width * 0.35..width * 0.35)
                })
                .collect()
        };
        slots.shuffle(&mut rng);
        let modes = ["am", "nfm", "wfm", "usb", "lsb"];
        let files = self.files.lock().unwrap_or_else(|e| e.into_inner());
        let file_refs: Vec<(String, String, Arc<Vec<f32>>)> = files
            .iter()
            .map(|f| (f.name.clone(), f.path.clone(), f.audio.clone()))
            .collect();
        let mut stations = Vec::with_capacity(count);
        for i in 0..count {
            let mode = if cfg.modulation != "random" {
                cfg.modulation.clone()
            } else {
                modes[rng.gen_range(0..modes.len())].to_string()
            };
            let (name, path, audio) = if !file_refs.is_empty() {
                file_refs[i % file_refs.len()].clone()
            } else {
                let f = 420.0 + 170.0 * (i % 5) as f64;
                (format!("Тестовий тон {:.0} Гц", f), String::new(), synthetic_tone(f))
            };
            let freq = (center as f64 + slots[i] * span).round().max(1.0) as u64;
            let start_pos = if cfg.seed > 0 {
                0.0
            } else {
                rng.gen_range(0.0..audio.len().max(1) as f64)
            };
            stations.push(Station {
                name,
                path,
                freq,
                mode,
                snr_db: cfg.snr_db,
                audio,
                pos: start_pos,
                phase: 0.0,
                carrier_phase: rng.gen_range(0.0..(2.0 * PI)),
            });
        }
        *self.stations.lock().unwrap_or_else(|e| e.into_inner()) = stations;
    }

    fn status_json(&self) -> Value {
        let cfg = self.settings.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner()) as f64;
        let files: Vec<String> = self
            .files
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .take(200)
            .map(|f| f.name.clone())
            .collect();
        let stations: Vec<Value> = self
            .stations
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .map(|s| {
                json!({
                    "name": s.name,
                    "path": s.path,
                    "freq_hz": s.freq,
                    "offset_hz": s.freq as i64 - freq as i64,
                    "mode": s.mode,
                    "snr_db": s.snr_db,
                })
            })
            .collect();
        json!({
            "active": true,
            "folder": cfg.folder,
            "files": self.files.lock().unwrap_or_else(|e| e.into_inner()).len(),
            "file_names": files,
            "stations": stations,
            "window_center_hz": *self.window_center.lock().unwrap_or_else(|e| e.into_inner()),
            "span_hz": self.sample_rate.load(Ordering::Relaxed),
        })
    }

    fn read_block(&self) -> Result<AudioChunk, String> {
        let rate = self.sample_rate.load(Ordering::Relaxed) as f64;
        let n = ((rate * CHUNK_SECONDS).round() as usize).max(256);
        let sigma = 0.012f32;
        let mut rng = rand::thread_rng();
        let noise_scale = sigma / 2.0f32.sqrt();
        let mut iq: Vec<Complex32> = (0..n)
            .map(|_| Complex32::new(rng.gen::<f32>() * noise_scale, rng.gen::<f32>() * noise_scale))
            .collect();
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner()) as f64;
        let t_audio = AUDIO_SR / rate;
        let mut stations = self.stations.lock().unwrap_or_else(|e| e.into_inner());
        for st in stations.iter_mut() {
            let offset = st.freq as f64 - freq;
            if offset.abs() > rate * 0.49 || st.audio.is_empty() {
                continue;
            }
            let len = st.audio.len();
            let mut audio = Vec::with_capacity(n);
            let mut p = st.pos;
            for _ in 0..n {
                let idx = (p.floor() as usize) % len;
                let next = (idx + 1) % len;
                let frac = (p - p.floor()) as f32;
                audio.push(st.audio[idx] * (1.0 - frac) + st.audio[next] * frac);
                p += t_audio;
            }
            st.pos = p % len as f64;
            let amp = sigma * 2.0f32.sqrt() * 10.0f32.powf(st.snr_db as f32 / 20.0);
            let mut base: Vec<Complex32> = vec![Complex32::new(0.0, 0.0); n];
            match st.mode.as_str() {
                "am" => {
                    for i in 0..n {
                        base[i] = Complex32::new((0.35 + 0.75 * audio[i]) * amp, 0.0);
                    }
                }
                "nfm" | "wfm" => {
                    let dev = if st.mode == "nfm" { 3500.0 } else { 75000.0 };
                    let mut phase = st.phase;
                    for i in 0..n {
                        phase += 2.0 * PI * dev * audio[i] as f64 / rate;
                        base[i] = Complex32::new(phase.cos() as f32 * amp, phase.sin() as f32 * amp);
                    }
                    st.phase = phase % (2.0 * PI);
                }
                _ => {
                    let mut planner = FftPlanner::<f32>::new();
                    let fft = planner.plan_fft_forward(n);
                    let inv = planner.plan_fft_inverse(n);
                    let mut buf: Vec<Complex32> = audio.iter().map(|v| Complex32::new(*v, 0.0)).collect();
                    fft.process(&mut buf);
                    for (i, c) in buf.iter_mut().enumerate() {
                        let gain = if i == 0 {
                            1.0
                        } else if n % 2 == 0 && i == n / 2 {
                            1.0
                        } else if i < (n + 1) / 2 {
                            2.0
                        } else {
                            0.0
                        };
                        *c *= gain;
                    }
                    inv.process(&mut buf);
                    let scale = amp * 0.8 / n as f32;
                    for i in 0..n {
                        let a = buf[i] * scale;
                        base[i] = if st.mode == "lsb" { a.conj() } else { a };
                    }
                }
            }
            let mut cphase = st.carrier_phase;
            let step = 2.0 * PI * offset / rate;
            for i in 0..n {
                let carrier = Complex32::new(cphase.cos() as f32, cphase.sin() as f32);
                iq[i] += base[i] * carrier;
                cphase += step;
            }
            st.carrier_phase = cphase % (2.0 * PI);
        }
        let peak = iq.iter().map(|c| c.norm()).fold(0.0f32, f32::max);
        if peak > 0.98 {
            let sc = 0.98 / peak;
            for c in iq.iter_mut() {
                *c *= sc;
            }
        }
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        Ok(dsp.mock_demod_iq(&iq))
    }
}

#[derive(Clone)]
pub struct MockDevice {
    inner: Arc<Inner>,
}

impl MockDevice {
    pub fn new(dev_id: &str) -> Self {
        let settings = if config::is_initialized() {
            config::global().mock_settings()
        } else {
            MockSettings::default()
        };
        let rate = DEFAULT_RATE;
        let info = SdrInfo {
            id: dev_id.into(),
            name: "Mock SDR (емулятор)".into(),
            driver: "mock".into(),
            min_freq: 24_000_000,
            max_freq: 1_700_000_000,
            sample_rate: rate as u64,
            connected: true,
            tuner: "mock".into(),
            max_sample_rate: MAX_RATE as u64,
            gain_db: None,
        };
        let inner = Arc::new(Inner {
            info: Mutex::new(info),
            settings: Mutex::new(settings.clone()),
            files: Mutex::new(Vec::new()),
            stations: Mutex::new(Vec::new()),
            freq: Mutex::new(145_500_000),
            window_center: Mutex::new(145_500_000),
            sample_rate: AtomicU64::new(rate as u64),
            layout_counter: AtomicU64::new(0),
            dsp: Arc::new(Mutex::new(Dsp::mock_new(rate))),
        });
        inner.apply_settings(settings);
        Self { inner }
    }

    pub fn normalize_sample_rate(hz: u64) -> u32 {
        hz.clamp(MIN_RATE as u64, MAX_RATE as u64) as u32
    }

    pub fn apply_mock_settings(&self, settings: MockSettings) -> Value {
        self.inner.apply_settings(settings);
        self.inner.status_json()
    }

    pub fn reshuffle(&self) -> Value {
        self.inner.layout_counter.fetch_add(1, Ordering::SeqCst);
        self.inner.layout_stations(true);
        self.inner.status_json()
    }

    pub fn mock_status(&self) -> Value {
        self.inner.status_json()
    }
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[async_trait]
impl SdrDevice for MockDevice {
    fn info(&self) -> SdrInfo {
        self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn sample_rate(&self) -> u32 {
        self.inner.sample_rate.load(Ordering::Relaxed) as u32
    }

    fn normalize_sample_rate(&self, hz: u32) -> u32 {
        MockDevice::normalize_sample_rate(hz as u64)
    }

    fn set_compute_mode(&self, mode: &str) {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).mock_set_compute_mode(mode);
    }

    fn hardware_options(&self) -> Option<Value> {
        Some(json!({
            "mock": true,
            "folder": self.inner.settings.lock().unwrap_or_else(|e| e.into_inner()).folder,
            "stations": self.inner.stations.lock().unwrap_or_else(|e| e.into_inner()).len(),
        }))
    }

    async fn open(&self) -> Result<(), String> {
        self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).connected = true;
        Ok(())
    }
    async fn close(&self) -> Result<(), String> {
        self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).connected = false;
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let span = self.sample_rate() as f64;
        let center = *self.inner.window_center.lock().unwrap_or_else(|e| e.into_inner());
        *self.inner.freq.lock().unwrap_or_else(|e| e.into_inner()) = freq;
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .mock_prepare_tune(freq, mode);
        if (freq as f64 - center as f64).abs() > span * 0.48
            || self.inner.stations.lock().unwrap_or_else(|e| e.into_inner()).is_empty()
        {
            *self.inner.window_center.lock().unwrap_or_else(|e| e.into_inner()) = freq;
            self.inner.layout_stations(false);
        }
        Ok(())
    }

    fn set_offset(&self, hz: i64) -> bool {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).mock_set_offset(hz)
    }

    fn set_spectrum_bins(&self, bins: usize) {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).mock_set_spectrum_bins(bins);
    }

    fn set_bandwidth(&self, hz: Option<u32>) {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).mock_set_bandwidth(hz);
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .mock_set_waterfall_config(avg, flatten);
    }

    fn set_spectrum_fps(&self, fps: &str) {
        self.inner.dsp.lock().unwrap_or_else(|e| e.into_inner()).mock_set_spectrum_fps(fps);
    }

    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .mock_set_channel_filter(window, order, audio);
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        match db {
            None => {
                self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = None;
                true
            }
            Some(v) if v.is_finite() => {
                self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db =
                    Some((v.clamp(0.0, 50.0) * 10.0).round() / 10.0);
                true
            }
            _ => false,
        }
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        if !(MIN_RATE..=MAX_RATE).contains(&hz) {
            return false;
        }
        self.inner.sample_rate.store(hz as u64, Ordering::Relaxed);
        self.inner.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate = hz as u64;
        self.inner
            .dsp
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .mock_set_sample_rate(hz);
        self.inner.layout_stations(true);
        true
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        let inner = self.inner.clone();
        let chunk = tokio::task::spawn_blocking(move || inner.read_block())
            .await
            .map_err(|e| format!("mock worker failed: {e}"))??;
        tokio::time::sleep(Duration::from_millis((CHUNK_SECONDS * 1000.0) as u64)).await;
        Ok(chunk)
    }

    async fn skip(&self) -> Result<(), String> {
        tokio::time::sleep(Duration::from_millis(10)).await;
        Ok(())
    }

    async fn drain(&self) -> Result<usize, String> {
        Ok(0)
    }

    fn last_error(&self) -> String {
        let _ = now_secs();
        String::new()
    }

    fn mock_status(&self) -> Option<Value> {
        Some(self.inner.status_json())
    }

    fn apply_mock_settings(&self, settings: MockSettings) -> Option<Value> {
        self.inner.apply_settings(settings);
        Some(self.inner.status_json())
    }

    fn reshuffle_mock(&self) -> Option<Value> {
        self.inner.layout_counter.fetch_add(1, Ordering::SeqCst);
        self.inner.layout_stations(true);
        Some(self.inner.status_json())
    }
}
