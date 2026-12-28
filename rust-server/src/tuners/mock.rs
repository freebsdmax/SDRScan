// SPDX-License-Identifier: GPL-3.0-or-later
//! Configurable SDR emulator for development and client testing (port of mock.py).
//!
//! WAV files from a folder are played as simultaneous virtual stations inside
//! the current visible span (up to 50 MS/s); a finished file retunes only its
//! own station.  Audio and spectrum are synthesized analytically; the wideband
//! scanner additionally gets real IQ at up to 8 MS/s plus the matching
//! panorama, so scanning/recording/filter tests work even on a 50 MHz span.
use super::base::{AudioChunk, SdrDevice};
use crate::config::{self, MockSettings};
use crate::models::SdrInfo;
use async_trait::async_trait;
use num_complex::Complex32;
use rand::rngs::StdRng;
use rand::seq::SliceRandom;
use rand::{Rng, SeedableRng};
use serde_json::{json, Value};
use std::f64::consts::PI;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const AUDIO_SR: f64 = 16000.0;
const CHUNK_SAMPLES: usize = 1600; // 100 ms audio
const MIN_RATE: u32 = 240_000;
const MAX_RATE: u32 = 50_000_000;
const DEFAULT_RATE: u32 = 240_000;
const SPECTRUM_BINS: usize = 1024;
const SPECTRUM_LO_DB: f32 = -10.0;
const SPECTRUM_HI_DB: f32 = 30.0;
const IQ_LUT_BITS: u32 = 13;
const IQ_LUT_LEN: usize = 1 << IQ_LUT_BITS;
const IQ_LUT_MASK: usize = IQ_LUT_LEN - 1;
const IQ_SIGMA: f32 = 0.01;
// Overall IQ noise/signal level: RF SNR stays snr_db, while demodulated audio
// lands at a normal listening level for the scanner's voice/noise gate.
const IQ_GAIN: f32 = 100.0;

fn iq_lut() -> &'static [Complex32; IQ_LUT_LEN] {
    static LUT: OnceLock<[Complex32; IQ_LUT_LEN]> = OnceLock::new();
    LUT.get_or_init(|| {
        let mut arr = [Complex32::new(1.0, 0.0); IQ_LUT_LEN];
        for (k, item) in arr.iter_mut().enumerate() {
            let ph = 2.0 * PI * k as f64 / IQ_LUT_LEN as f64;
            *item = Complex32::new(ph.cos() as f32, ph.sin() as f32);
        }
        arr
    })
}

fn audio_rms(audio: &[f32]) -> f32 {
    if audio.is_empty() {
        return 0.0;
    }
    let sum: f64 = audio.iter().map(|v| (*v as f64) * (*v as f64)).sum();
    (sum / audio.len() as f64).sqrt() as f32
}

struct Station {
    name: String,
    path: String,
    freq: u64,
    mode: String,
    snr_db: f64,
    audio: Arc<Vec<f32>>,
    rms: f32,
    pos: usize,
    ended: bool,
    iq_pos: f64,
    iq_phase: f64,
    iq_carrier: f64,
    lp_a: f32,
    lp_b: f32,
    hp_a: f32,
    hp_b: f32,
}

struct Inner {
    info: Mutex<SdrInfo>,
    settings: Mutex<MockSettings>,
    files: Mutex<Vec<(String, String, Arc<Vec<f32>>)>>,
    stations: Mutex<Vec<Station>>,
    freq: Mutex<u64>,
    window_center: Mutex<u64>,
    sample_rate: AtomicU64,
    layout_counter: AtomicU64,
    file_cursor: AtomicUsize,
    active: Mutex<usize>,
    recv_mode: Mutex<String>,
    noise_state: Mutex<Vec<f32>>,
    next_emit_ms: Mutex<u64>,
    next_iq_emit_ms: Mutex<u64>,
    wideband_iq: std::sync::atomic::AtomicBool,
    bins: AtomicUsize,
    bandwidth: Mutex<Option<u32>>,
    offset: Mutex<i64>,
    waterfall_avg: Mutex<u32>,
    waterfall_flatten: Mutex<bool>,
}

fn channel_bw(mode: &str) -> f64 {
    match mode {
        "wfm" => 200_000.0,
        "am" => 9_000.0,
        "usb" | "lsb" => 3_000.0,
        _ => 12_500.0,
    }
}

fn filter_cutoffs(mode: &str) -> (f32, f32) {
    match mode {
        "am" => (5200.0, 100.0),
        "wfm" => (7800.0, 30.0),
        "usb" | "lsb" => (2800.0, 300.0),
        _ => (3400.0, 300.0),
    }
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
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
    let n = (AUDIO_SR * 3.0) as usize;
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
        *self.files.lock().unwrap_or_else(|e| e.into_inner()) = files;
        self.layout_stations(true);
        let count = self.stations.lock().unwrap_or_else(|e| e.into_inner()).len();
        let files_len = self.files.lock().unwrap_or_else(|e| e.into_inner()).len();
        eprintln!(
            "[tuners] mock emulator: folder={} files={} stations={} mode={} snr={:.1} hop={}",
            if settings.folder.trim().is_empty() { "—" } else { settings.folder.trim() },
            files_len,
            count,
            settings.modulation,
            settings.snr_db,
            settings.hop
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
        let mut center = *self.window_center.lock().unwrap_or_else(|e| e.into_inner());
        if center == 0 {
            center = *self.freq.lock().unwrap_or_else(|e| e.into_inner());
        }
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
        let files = self.files.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let mut stations = Vec::with_capacity(count);
        for i in 0..count {
            let mode = if cfg.modulation != "random" {
                cfg.modulation.clone()
            } else {
                modes[rng.gen_range(0..modes.len())].to_string()
            };
            let (name, path, audio) = if !files.is_empty() {
                files[i % files.len()].clone()
            } else {
                let f = 420.0 + 170.0 * (i % 5) as f64;
                (format!("Тестовий тон {:.0} Гц", f), String::new(), synthetic_tone(f))
            };
            let freq = (center as f64 + slots[i] * span).round().max(1.0) as u64;
            let start = if cfg.seed > 0 || audio.is_empty() {
                0
            } else {
                rng.gen_range(0..audio.len())
            };
            let rms = audio_rms(&audio);
            stations.push(Station {
                name,
                path,
                freq,
                mode,
                snr_db: cfg.snr_db,
                audio,
                rms,
                pos: start,
                ended: false,
                iq_pos: 0.0,
                iq_phase: 0.0,
                iq_carrier: rng.gen_range(0.0..(2.0 * PI)),
                lp_a: 0.0,
                lp_b: 0.0,
                hp_a: 0.0,
                hp_b: 0.0,
            });
        }
        self.file_cursor.store(count, Ordering::SeqCst);
        *self.stations.lock().unwrap_or_else(|e| e.into_inner()) = stations;
        *self.active.lock().unwrap_or_else(|e| e.into_inner()) = 0;
    }

    fn retune_station(&self, stations: &mut [Station], index: usize, rng: &mut impl Rng) {
        // A station whose WAV finished takes a new random frequency in the
        // visible span (and the next WAV from the folder).  Other stations
        // keep their current frequency/file untouched.
        let span = self.sample_rate.load(Ordering::Relaxed) as f64;
        let center = *self.window_center.lock().unwrap_or_else(|e| e.into_inner());
        let old = stations[index].freq;
        let min_sep = (span * 0.05).max(30_000.0);
        let mut chosen: Option<u64> = None;
        for _ in 0..30 {
            let cand = (center as f64 + rng.gen_range(-0.42..0.42) * span).round().max(1.0) as u64;
            if (cand as f64 - old as f64).abs() < min_sep * 0.5 {
                continue;
            }
            if stations
                .iter()
                .enumerate()
                .all(|(j, o)| j == index || (o.freq as f64 - cand as f64).abs() >= min_sep)
            {
                chosen = Some(cand);
                break;
            }
        }
        let freq = chosen.unwrap_or_else(|| {
            (center as f64 + rng.gen_range(-0.42..0.42) * span).round().max(1.0) as u64
        });
        let files = self.files.lock().unwrap_or_else(|e| e.into_inner()).clone();
        if !files.is_empty() {
            let cursor = self.file_cursor.fetch_add(1, Ordering::Relaxed);
            let (name, path, audio) = files[cursor % files.len()].clone();
            let st = &mut stations[index];
            st.name = name;
            st.path = path;
            st.rms = audio_rms(&audio);
            st.audio = audio;
        }
        let st = &mut stations[index];
        st.freq = freq;
        st.pos = 0;
        st.ended = false;
        st.iq_pos = 0.0;
        st.iq_phase = 0.0;
        st.iq_carrier = rng.gen_range(0.0..(2.0 * PI));
        st.lp_a = 0.0;
        st.lp_b = 0.0;
        st.hp_a = 0.0;
        st.hp_b = 0.0;
    }

    fn status_json(&self) -> Value {
        let cfg = self.settings.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner()) as f64;
        let active_idx = *self.active.lock().unwrap_or_else(|e| e.into_inner());
        let files: Vec<String> = self
            .files
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .take(200)
            .map(|f| f.0.clone())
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
                    "active": true,
                })
            })
            .collect();
        json!({
            "active": true,
            "folder": cfg.folder,
            "files": self.files.lock().unwrap_or_else(|e| e.into_inner()).len(),
            "file_names": files,
            "hop": false,
            "active_index": active_idx,
            "stations": stations,
            "window_center_hz": *self.window_center.lock().unwrap_or_else(|e| e.into_inner()),
            "span_hz": self.sample_rate.load(Ordering::Relaxed),
        })
    }

    fn render_audio(&self, stations: &mut [Station], indices: &[usize], rng: &mut impl Rng) -> (Vec<f32>, bool) {
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner());
        let offset = *self.offset.lock().unwrap_or_else(|e| e.into_inner());
        let vfo = freq as f64 + offset as f64;
        let recv_mode = self.recv_mode.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let mut out = vec![0.0f32; CHUNK_SAMPLES];
        let mut audible = false;
        for &idx in indices {
            let st = &mut stations[idx];
            st.ended = false;
            let tol = 15_000.0f64.max(channel_bw(&st.mode) * 0.55);
            let len = st.audio.len();
            if len == 0 {
                continue;
            }
            let start = st.pos % len;
            let take = CHUNK_SAMPLES.min(len - start);
            let ended = start + take >= len;
            let near = (st.freq as f64 - vfo).abs() <= tol;
            if !near {
                // All stations advance in real time, but only the one at the
                // selected VFO (LO centre + click offset) is audible.
                st.pos = if ended { 0 } else { start + take };
                st.ended = ended;
                continue;
            }
            audible = true;
            let (lp_hz, hp_hz) = filter_cutoffs(&st.mode);
            let lp_alpha = 1.0 - (-2.0 * PI * lp_hz as f64 / AUDIO_SR).exp() as f32;
            let hp_alpha = 1.0 - (-2.0 * PI * hp_hz as f64 / AUDIO_SR).exp() as f32;
            let mismatch = st.mode != recv_mode;
            // WAV recordings already contain their own noise; do not overlay
            // synthetic noise on the recorded audio.
            let fade = 80usize;
            for i in 0..CHUNK_SAMPLES {
                let mut x = if i < take { st.audio[start + i] } else { 0.0 };
                if start == 0 && i < fade && i < take {
                    x *= i as f32 / fade as f32;
                }
                if start + take >= len && i < take && take - i <= fade {
                    x *= (take - 1 - i) as f32 / fade as f32;
                }
                st.lp_a += lp_alpha * (x - st.lp_a);
                st.lp_b += lp_alpha * (st.lp_a - st.lp_b);
                st.hp_a += hp_alpha * (st.lp_b - st.hp_a);
                st.hp_b += hp_alpha * (st.hp_a - st.hp_b);
                let mut y = st.lp_b - st.hp_b;
                if mismatch {
                    y *= 0.22;
                }
                out[i] += y;
            }
            st.pos = if ended { 0 } else { start + take };
            st.ended = ended;
        }
        // Finished stations change frequency and move to the next WAV.
        for &idx in indices {
            if stations[idx].ended {
                self.retune_station(stations, idx, rng);
            }
        }
        for x in out.iter_mut() {
            *x = x.clamp(-1.0, 1.0);
        }
        (out, audible)
    }

    fn render_noise(&self, bins: usize, rng: &mut impl Rng) -> Vec<f32> {
        let mut state = self.noise_state.lock().unwrap_or_else(|e| e.into_inner());
        if state.len() != bins {
            *state = vec![0.0f32; bins];
        }
        let anchors_n = (bins / 16).max(8);
        let anchors: Vec<f32> = (0..=anchors_n)
            .map(|_| {
                let u = rng.gen::<f32>() + rng.gen::<f32>() + rng.gen::<f32>() - 1.5;
                u * 3.2
            })
            .collect();
        for i in 0..bins {
            let x = i as f32 * anchors_n as f32 / (bins.saturating_sub(1).max(1)) as f32;
            let lo = (x.floor() as usize).min(anchors_n);
            let hi = (lo + 1).min(anchors_n);
            let frac = x - lo as f32;
            let ripple = anchors[lo] * (1.0 - frac) + anchors[hi] * frac;
            let grain = (rng.gen::<f32>() * 2.0 - 1.0) * 2.6;
            let fresh = ripple + grain;
            state[i] = state[i] * 0.80 + fresh * 0.20;
        }
        state.clone()
    }

    fn render_spectrum(&self, stations: &[Station], indices: &[usize], rng: &mut impl Rng) -> Vec<u8> {
        let span = self.sample_rate.load(Ordering::Relaxed) as f64;
        self.render_spectrum_span(stations, indices, rng, span)
    }

    fn render_spectrum_span(
        &self,
        stations: &[Station],
        indices: &[usize],
        rng: &mut impl Rng,
        span: f64,
    ) -> Vec<u8> {
        let bins = self.bins();
        let span = if span > 0.0 {
            span
        } else {
            self.sample_rate.load(Ordering::Relaxed) as f64
        };
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner());
        let mut db = self.render_noise(bins, rng);
        for &idx in indices {
            let st = &stations[idx];
            let offset = st.freq as f64 - freq as f64;
            if offset.abs() > span * 0.49 {
                continue;
            }
            let pos = bins as f64 / 2.0 + offset / span * bins as f64;
            if pos < -2.0 || pos > bins as f64 + 2.0 {
                continue;
            }
            let bw = channel_bw(&st.mode);
            // FWHM == channel bandwidth, quartic (super-Gaussian) skirts.
            let hw = ((bw / span) * bins as f64 * 0.5).max(1.0);
            let radius = (hw * 2.0).ceil().max(3.0) as i32;
            let center = pos.round() as i32;
            let local_floor = db[center.clamp(0, bins as i32 - 1) as usize];
            let peak = (local_floor + st.snr_db as f32).clamp(1.0, SPECTRUM_HI_DB);
            let lo = (center - radius).max(0) as usize;
            let hi = (center + radius + 1).min(bins as i32) as usize;
            let ln2 = std::f64::consts::LN_2;
            for i in lo..hi {
                let u = (i as f64 - pos).abs() / hw;
                let val = peak * (-ln2 * u.powi(4)).exp() as f32;
                if val > db[i] {
                    db[i] = val;
                }
            }
        }
        let scale = 255.0 / (SPECTRUM_HI_DB - SPECTRUM_LO_DB);
        db.iter()
            .map(|v| ((*v - SPECTRUM_LO_DB) * scale).clamp(0.0, 255.0) as u8)
            .collect()
    }

    fn bins(&self) -> usize {
        let b = self.bins.load(Ordering::Relaxed);
        if (128..=4096).contains(&b) && b.is_power_of_two() { b } else { SPECTRUM_BINS }
    }

    fn render_raw_iq(&self) -> Result<(Arc<Vec<Complex32>>, Vec<u8>), String> {
        let rate = self
            .sample_rate
            .load(Ordering::Relaxed)
            .min(8_000_000)
            .max(MIN_RATE as u64) as f64;
        // Whole number of 16 kHz audio samples per IQ block, like the Python
        // emulator, so iq_pos stays integral and playback drifts by <1 sample.
        let mut audio_per_block = 256usize;
        let mut n = (audio_per_block as f64 * rate / AUDIO_SR).round() as usize;
        if n > 262_144 {
            audio_per_block = ((262_144.0 * AUDIO_SR / rate).floor() as usize).max(1);
            n = (audio_per_block as f64 * rate / AUDIO_SR).round() as usize;
        }
        n = n.max(2048);
        let sigma = IQ_SIGMA * IQ_GAIN;
        let lut = iq_lut();
        let mut rng = rand::thread_rng();
        // Uniform complex noise with per-component variance sigma^2 / 2.
        let n_scale = sigma * 1.5f32.sqrt();
        let mut iq: Vec<Complex32> = Vec::with_capacity(n);
        let mut seed: u64 = rng.gen::<u64>() | 1;
        for _ in 0..n {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            let u1 = ((seed >> 40) as f32) / 16_777_216.0f32;
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            let u2 = ((seed >> 40) as f32) / 16_777_216.0f32;
            iq.push(Complex32::new(
                (u1 * 2.0 - 1.0) * n_scale,
                (u2 * 2.0 - 1.0) * n_scale,
            ));
        }
        let freq = *self.freq.lock().unwrap_or_else(|e| e.into_inner());
        let audio_step = AUDIO_SR / rate;
        let mut stations = self.stations.lock().unwrap_or_else(|e| e.into_inner());
        let indices: Vec<usize> = (0..stations.len()).collect();
        let mut ended: Vec<usize> = Vec::new();
        let lut_len = IQ_LUT_LEN as f64;
        for (idx, st) in stations.iter_mut().enumerate() {
            let offset = st.freq as f64 - freq as f64;
            if offset.abs() > rate * 0.49 || st.audio.is_empty() {
                continue;
            }
            let len = st.audio.len();
            let len_f = len as f64;
            let mode = st.mode.clone();
            let is_am = mode == "am";
            let is_fm = mode == "nfm" || mode == "wfm";
            let bw = channel_bw(&mode) as f32;
            let noise_pow = sigma * sigma * (bw / rate as f32);
            let sig_pow = noise_pow * 10.0f32.powf(st.snr_db as f32 / 10.0);
            let rms = st.rms.max(1e-4);
            let amp = if is_am {
                (sig_pow / (0.1225 + 0.5625 * rms * rms).max(1e-6)).sqrt()
            } else if is_fm {
                sig_pow.sqrt()
            } else {
                (sig_pow / (0.49 * rms * rms).max(1e-6)).sqrt()
            };
            let dev = if mode == "wfm" { 75_000.0 } else { 3_500.0 };
            let fm_scale = dev / AUDIO_SR * lut_len;
            let omega = offset / rate; // cycles per sample
            let mut cph = (st.iq_carrier / (2.0 * PI)).rem_euclid(1.0) * lut_len;
            let cstep = omega * lut_len;
            let mut fph = (st.iq_phase / (2.0 * PI)).rem_euclid(1.0) * lut_len;
            let mut pos = st.iq_pos;
            for i in 0..n {
                let a = if pos < len_f {
                    let lo = pos as usize;
                    let frac = (pos - lo as f64) as f32;
                    let v0 = st.audio[lo];
                    let v1 = if lo + 1 < len { st.audio[lo + 1] } else { 0.0 };
                    v0 + (v1 - v0) * frac
                } else {
                    0.0
                };
                let ci = (cph as usize) & IQ_LUT_MASK;
                let c = lut[ci];
                if is_fm {
                    fph += fm_scale * a as f64;
                    if !(0.0..lut_len).contains(&fph) {
                        fph = fph.rem_euclid(lut_len);
                    }
                    let bi = (fph as usize) & IQ_LUT_MASK;
                    let b = lut[bi] * amp;
                    iq[i] += b * c;
                } else {
                    let base = if is_am {
                        (0.35 + 0.75 * a) * amp
                    } else {
                        0.7 * a * amp
                    };
                    iq[i].re += base * c.re;
                    iq[i].im += base * c.im;
                }
                cph += cstep;
                if cph >= lut_len {
                    cph -= lut_len;
                } else if cph < 0.0 {
                    cph += lut_len;
                }
                pos += audio_step;
            }
            st.iq_phase = fph / lut_len * (2.0 * PI);
            st.iq_carrier = cph / lut_len * (2.0 * PI);
            st.iq_pos += audio_per_block as f64;
            if st.iq_pos >= len_f {
                ended.push(idx);
            }
        }
        let mut rng2 = rand::thread_rng();
        let spectrum = self.render_spectrum_span(&stations, &indices, &mut rng2, rate);
        for idx in ended {
            if idx < stations.len() {
                self.retune_station(&mut stations, idx, &mut rng);
            }
        }
        Ok((Arc::new(iq), spectrum))
    }

    fn read_block(&self) -> Result<AudioChunk, String> {
        let mut stations = self.stations.lock().unwrap_or_else(|e| e.into_inner());
        if stations.is_empty() {
            drop(stations);
            self.layout_stations(true);
            stations = self.stations.lock().unwrap_or_else(|e| e.into_inner());
        }
        let indices: Vec<usize> = (0..stations.len()).collect();
        let mut rng = rand::thread_rng();
        let (mut audio, audible) = self.render_audio(&mut stations, &indices, &mut rng);
        let spectrum = self.render_spectrum(&stations, &indices, &mut rng);
        let bins = spectrum.len();
        let rate = self.sample_rate.load(Ordering::Relaxed) as f64;
        let snr = self.settings.lock().unwrap_or_else(|e| e.into_inner()).snr_db;
        let rssi = if audible { -80.0 + snr.min(50.0) } else { -82.0 };
        let mut pcm = Vec::with_capacity(CHUNK_SAMPLES * 2);
        for v in audio.drain(..) {
            pcm.extend_from_slice(&((v * 32767.0) as i16).to_le_bytes());
        }
        Ok(AudioChunk {
            pcm,
            rssi,
            ts: now_secs(),
            spectrum: Some(spectrum),
            spectrum_bins: bins,
            spectrum_span_hz: rate,
            noise_db: Some(-80.0),
            ..Default::default()
        })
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
        let info = SdrInfo {
            id: dev_id.into(),
            name: "Mock SDR (емулятор)".into(),
            driver: "mock".into(),
            min_freq: 24_000_000,
            max_freq: 1_700_000_000,
            sample_rate: DEFAULT_RATE as u64,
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
            sample_rate: AtomicU64::new(DEFAULT_RATE as u64),
            layout_counter: AtomicU64::new(0),
            file_cursor: AtomicUsize::new(0),
            active: Mutex::new(0),
            recv_mode: Mutex::new("nfm".into()),
            noise_state: Mutex::new(Vec::new()),
            next_emit_ms: Mutex::new(0),
            next_iq_emit_ms: Mutex::new(0),
            wideband_iq: std::sync::atomic::AtomicBool::new(false),
            bins: AtomicUsize::new(SPECTRUM_BINS),
            bandwidth: Mutex::new(None),
            offset: Mutex::new(0),
            waterfall_avg: Mutex::new(2),
            waterfall_flatten: Mutex::new(true),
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

    fn set_wideband_iq_enabled(&self, enabled: bool) {
        self.inner.wideband_iq.store(enabled, Ordering::SeqCst);
    }

    fn wideband_sample_rate(&self) -> Option<u64> {
        Some(
            (self.sample_rate().max(1) as u64)
                .min(8_000_000)
                .max(MIN_RATE as u64),
        )
    }

    fn hardware_options(&self) -> Option<Value> {
        Some(json!({
            "mock": true,
            "folder": self.inner.settings.lock().unwrap_or_else(|e| e.into_inner()).folder,
            "stations": self.inner.stations.lock().unwrap_or_else(|e| e.into_inner()).len(),
            "hop": false,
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
        *self.inner.recv_mode.lock().unwrap_or_else(|e| e.into_inner()) = mode.to_string();
        *self.inner.offset.lock().unwrap_or_else(|e| e.into_inner()) = 0;
        if (freq as f64 - center as f64).abs() > span * 0.48
            || self.inner.stations.lock().unwrap_or_else(|e| e.into_inner()).is_empty()
        {
            *self.inner.window_center.lock().unwrap_or_else(|e| e.into_inner()) = freq;
            self.inner.layout_stations(false);
        }
        Ok(())
    }

    fn set_offset(&self, hz: i64) -> bool {
        *self.inner.offset.lock().unwrap_or_else(|e| e.into_inner()) = hz;
        true
    }

    fn set_spectrum_bins(&self, bins: usize) {
        if (128..=4096).contains(&bins) && bins.is_power_of_two() {
            self.inner.bins.store(bins, Ordering::Relaxed);
        }
    }

    fn set_bandwidth(&self, hz: Option<u32>) {
        let mut bw = self.inner.bandwidth.lock().unwrap_or_else(|e| e.into_inner());
        match hz {
            None => *bw = None,
            Some(v) if (500..=250_000).contains(&v) => *bw = Some(v),
            _ => {}
        }
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        if let Some(a) = avg {
            *self.inner.waterfall_avg.lock().unwrap_or_else(|e| e.into_inner()) = a.clamp(1, 12);
        }
        if let Some(f) = flatten {
            *self.inner.waterfall_flatten.lock().unwrap_or_else(|e| e.into_inner()) = f;
        }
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
        self.inner.layout_stations(false);
        true
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        if self.inner.wideband_iq.load(Ordering::SeqCst) {
            let inner = self.inner.clone();
            let (iq, spectrum) =
                tokio::task::spawn_blocking(move || inner.render_raw_iq())
                    .await
                    .map_err(|e| format!("mock IQ worker failed: {e}"))??;
            let rate = (self.sample_rate().max(1) as u64)
                .min(8_000_000)
                .max(MIN_RATE as u64);
            let period_ms = ((iq.len() as u64 * 1000) / rate).max(1);
            let now_ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_millis() as u64)
                .unwrap_or(0);
            let delay_ms = {
                let mut next = self
                    .inner
                    .next_iq_emit_ms
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                if *next == 0 || now_ms > next.saturating_add(300) {
                    *next = now_ms + period_ms;
                }
                if *next > now_ms {
                    let wait = *next - now_ms;
                    *next += period_ms;
                    wait
                } else {
                    *next = now_ms + period_ms;
                    0
                }
            };
            if delay_ms > 0 {
                tokio::time::sleep(Duration::from_millis(delay_ms)).await;
            }
            let snr = self.inner.settings.lock().unwrap_or_else(|e| e.into_inner()).snr_db;
            // Noise floor of a channel with the tuned (tile) bandwidth in the
            // demodulator's dBFS scale.  The scanner rescales it by
            // chan_bw/ref_bw, so each virtual channel sees its real noise floor
            // and a station sits snr_db above it.
            let ref_bw = channel_bw(
                &self.inner.recv_mode.lock().unwrap_or_else(|e| e.into_inner()),
            ) as f32;
            let sigma = IQ_SIGMA * IQ_GAIN;
            let noise_db =
                10.0 * (sigma * sigma * ref_bw / rate as f32).max(1e-12).log10();
            let bins = spectrum.len();
            return Ok(AudioChunk {
                pcm: Vec::new(),
                rssi: (noise_db + snr.min(50.0) as f32) as f64,
                ts: now_secs(),
                spectrum: Some(spectrum),
                spectrum_bins: bins,
                spectrum_span_hz: rate as f64,
                raw_iq: Some(iq),
                raw_iq_scale: 1.0,
                noise_db: Some(noise_db as f64),
                ..Default::default()
            });
        }
        let inner = self.inner.clone();
        let chunk = tokio::task::spawn_blocking(move || inner.read_block())
            .await
            .map_err(|e| format!("mock worker failed: {e}"))??;
        // Real-time deadline pacing: one 100 ms chunk per 100 ms of wall clock,
        // independent of processing time (prevents bursts/underruns).
        let period_ms = (CHUNK_SAMPLES as u64 * 1000) / AUDIO_SR as u64; // 100 ms
        let now_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let delay_ms = {
            let mut next = self.inner.next_emit_ms.lock().unwrap_or_else(|e| e.into_inner());
            if *next == 0 || now_ms > next.saturating_add(300) {
                *next = now_ms + period_ms;
            }
            if *next > now_ms {
                let wait = *next - now_ms;
                *next += period_ms;
                wait
            } else {
                *next = now_ms + period_ms;
                0
            }
        };
        if delay_ms > 0 {
            tokio::time::sleep(Duration::from_millis(delay_ms)).await;
        }
        Ok(chunk)
    }

    async fn skip(&self) -> Result<(), String> {
        tokio::time::sleep(Duration::from_millis(10)).await;
        Ok(())
    }

    async fn drain(&self) -> Result<usize, String> {
        Ok(0)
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
