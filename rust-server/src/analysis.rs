// SPDX-License-Identifier: GPL-3.0-or-later
//! Signal classification for the scanner: voice/tone vs noise/static.
//! Port of app/analysis.py (AudioWindow + record-filter normalization).
use rustfft::num_complex::Complex32;
use rustfft::FftPlanner;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::VecDeque;

pub const SILENCE_RMS: f64 = 45.0;
pub const NOISE_FLATNESS: f64 = 0.42;
pub const VOICE_TONALITY: f64 = 0.15;
pub const TONE_RATIO: f64 = 0.94;
pub const TONE_FLATNESS: f64 = 0.025;
pub const TONE_PEAK_BINS: usize = 4;
pub const ENV_FRAME_MS: f64 = 20.0;
pub const ENV_WINDOW_MS: f64 = 500.0;
pub const ENV_STAT_FRAMES: usize = 16;
pub const ENV_MIN_FRAMES: usize = 8;
pub const ENV_STD_DB: f64 = 3.2;
pub const ENV_JITTER_DB: f64 = 1.8;
pub const ENV_ACTIVE_DB: f64 = -60.0;
pub const COMD_BANDS_HZ: [(f64, f64); 8] = [
    (300.0, 450.0),
    (450.0, 650.0),
    (650.0, 900.0),
    (900.0, 1250.0),
    (1250.0, 1700.0),
    (1700.0, 2300.0),
    (2300.0, 3000.0),
    (3000.0, 3600.0),
];
pub const COMD_MIN_CORR: f64 = 0.10;
pub const COMD_MIN_PAIR_SHARE: f64 = 0.50;
pub const COMD_PAIR_CORR: f64 = 0.15;
pub const COMD_MIN_STD_DB: f64 = 1.2;
pub const COMD_MAX_PEAK_SHARE: f64 = 0.30;
pub const COMD_PEAK_LO_HZ: f64 = 100.0;
pub const COMD_PEAK_HI_HZ: f64 = 6000.0;
pub const COMD_PEAK_HALF_BINS: usize = 2;
pub const VOICE_STEP_DB: f64 = 6.0;
pub const VOICE_MAX_FLATNESS: f64 = 0.40;
pub const VOICE_MOD_FRAMES: usize = 16;
pub const VOICE_MOD_RATE_LO: f64 = 2.0;
pub const VOICE_MOD_RATE_HI: f64 = 8.5;
pub const VOICE_MIN_MOD_SHARE: f64 = 0.40;
pub const WEAK_MIN_MOD_SHARE: f64 = 0.40;
pub const VOICE_HARMONIC_MAX_FLATNESS: f64 = 0.10;
pub const VOICE_HARMONIC_MIN_STD_DB: f64 = 1.3;
pub const VOICE_HARMONIC_MIN_JITTER_DB: f64 = 0.6;
pub const VOICE_HARMONIC_MIN_MOD_SHARE: f64 = 0.35;
pub const VOICE_HARMONIC_MIN_PEAK_SHARE: f64 = 0.14;
pub const VOICE_HARMONIC_MAX_PEAK_SHARE: f64 = 0.45;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
pub struct RecordFilter {
    pub voice_enabled: bool,
    pub voice_std_db: f64,
    pub voice_jitter_db: f64,
    pub voice_window_ms: f64,
    pub weak_enabled: bool,
    pub weak_min_corr: f64,
    pub weak_min_share: f64,
    pub weak_window_ms: f64,
    pub weak_max_peak: f64,
    pub weak_min_std_db: f64,
    pub weak_wait_ms: f64,
    pub weak_min_level_dbfs: f64,
    pub tone_enabled: bool,
    pub tone_purity: f64,
    pub tone_flatness: f64,
    pub confirm_percent: i64,
    /// Cut leading silence/static from a confirmed candidate recording.
    pub trim_lead: bool,
    /// SNR/mode-aware relaxation for weak narrow-band voice.
    pub auto_weak: bool,
}

impl Default for RecordFilter {
    fn default() -> Self {
        Self {
            voice_enabled: true,
            voice_std_db: ENV_STD_DB,
            voice_jitter_db: ENV_JITTER_DB,
            voice_window_ms: (ENV_STAT_FRAMES as f64) * ENV_FRAME_MS,
            weak_enabled: true,
            weak_min_corr: COMD_MIN_CORR,
            weak_min_share: COMD_MIN_PAIR_SHARE,
            weak_window_ms: 760.0,
            weak_max_peak: COMD_MAX_PEAK_SHARE,
            weak_min_std_db: COMD_MIN_STD_DB,
            weak_wait_ms: 1300.0,
            weak_min_level_dbfs: 0.0,
            tone_enabled: true,
            tone_purity: TONE_RATIO,
            tone_flatness: TONE_FLATNESS,
            confirm_percent: 33,
            trim_lead: true,
            auto_weak: true,
        }
    }
}

fn filter_bool(raw: Option<&Value>, default: bool) -> bool {
    match raw {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|v| v != 0.0).unwrap_or(default),
        Some(Value::String(s)) => match s.trim().to_lowercase().as_str() {
            "1" | "true" | "yes" | "on" | "так" => true,
            "0" | "false" | "no" | "off" | "ні" => false,
            _ => default,
        },
        _ => default,
    }
}

fn filter_num(raw: Option<&Value>, default: f64) -> f64 {
    match raw {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(default),
        Some(Value::String(s)) => s.trim().replace(',', ".").parse::<f64>().unwrap_or(default),
        _ => default,
    }
}

fn clamp(v: f64, lo: f64, hi: f64, fallback: f64) -> f64 {
    let v = if v.is_finite() { v } else { fallback };
    v.max(lo).min(hi)
}

/// Merge `data` over `base` (defaults when `base` is None) and clamp every value.
pub fn normalize_record_filter(data: Option<&Value>, base: Option<&RecordFilter>) -> RecordFilter {
    let mut out = base.cloned().unwrap_or_default();
    let def = RecordFilter::default();
    if let Some(Value::Object(obj)) = data {
        let get = |k: &str| obj.get(k).filter(|v| !v.is_null());
        if let Some(v) = get("voice_enabled") {
            out.voice_enabled = filter_bool(Some(v), def.voice_enabled);
        }
        if let Some(v) = get("weak_enabled") {
            out.weak_enabled = filter_bool(Some(v), def.weak_enabled);
        }
        if let Some(v) = get("tone_enabled") {
            out.tone_enabled = filter_bool(Some(v), def.tone_enabled);
        }
        if let Some(v) = get("trim_lead") {
            out.trim_lead = filter_bool(Some(v), def.trim_lead);
        }
        if let Some(v) = get("auto_weak") {
            out.auto_weak = filter_bool(Some(v), def.auto_weak);
        }
        let mut num = |key: &str, lo: f64, hi: f64, field: &mut f64| {
            if let Some(v) = get(key) {
                let val = filter_num(Some(v), *field);
                *field = clamp(val, lo, hi, *field);
            }
        };
        num("voice_std_db", 0.5, 12.0, &mut out.voice_std_db);
        num("voice_jitter_db", 0.2, 10.0, &mut out.voice_jitter_db);
        num("voice_window_ms", 100.0, 1500.0, &mut out.voice_window_ms);
        num("weak_min_corr", 0.0, 0.95, &mut out.weak_min_corr);
        num("weak_min_share", 0.0, 1.0, &mut out.weak_min_share);
        num("weak_window_ms", 300.0, 2000.0, &mut out.weak_window_ms);
        num("weak_max_peak", 0.02, 1.0, &mut out.weak_max_peak);
        num("weak_min_std_db", 0.0, 8.0, &mut out.weak_min_std_db);
        num("weak_wait_ms", 300.0, 5000.0, &mut out.weak_wait_ms);
        num("weak_min_level_dbfs", -80.0, 0.0, &mut out.weak_min_level_dbfs);
        num("tone_purity", 0.50, 0.999, &mut out.tone_purity);
        num("tone_flatness", 0.001, 0.30, &mut out.tone_flatness);
        if let Some(v) = get("confirm_percent") {
            let val = filter_num(Some(v), out.confirm_percent as f64).round();
            out.confirm_percent = val.max(10.0).min(90.0) as i64;
        }
    }
    out
}

/// Relax the configured record filter for weak narrow-band voice.
///
/// Only filters that already enable the weak-voice and voice detectors are
/// relaxed (the "strict" preset stays strict).  WFM/music and strong signals
/// (>= 14 dB) keep the configured thresholds unchanged.
pub fn effective_record_filter(base: &RecordFilter, mode: &str, snr_db: f64) -> RecordFilter {
    let narrow = matches!(
        mode.trim().to_lowercase().as_str(),
        "am" | "nfm" | "usb" | "lsb"
    );
    if !narrow || !base.weak_enabled || !base.voice_enabled || !base.auto_weak {
        return base.clone();
    }
    if !snr_db.is_finite() || snr_db >= 14.0 {
        return base.clone();
    }
    let mut out = base.clone();
    out.voice_std_db = out.voice_std_db.min(2.2);
    out.voice_jitter_db = out.voice_jitter_db.min(1.2);
    out.weak_min_corr = out.weak_min_corr.min(0.06);
    out.weak_min_share = out.weak_min_share.min(0.30);
    out.weak_min_std_db = out.weak_min_std_db.min(0.8);
    out
}

pub fn builtin_record_filters() -> Value {
    let mut m = Map::new();
    m.insert(
        "weak_am".into(),
        serde_json::json!({
            "confirm_percent": 15, "voice_std_db": 2.2, "voice_jitter_db": 1.2,
            "weak_min_corr": 0.06, "weak_min_share": 0.30, "weak_min_std_db": 0.8,
            "weak_wait_ms": 1800.0, "tone_enabled": true
        }),
    );
    m.insert(
        "sensitive".into(),
        serde_json::json!({
            "voice_std_db": 2.8, "voice_jitter_db": 1.5, "weak_min_corr": 0.08,
            "weak_min_share": 0.42, "weak_min_std_db": 1.1, "weak_wait_ms": 1600.0,
            "confirm_percent": 30
        }),
    );
    m.insert("balanced".into(), Value::Object(Map::new()));
    m.insert(
        "strict".into(),
        serde_json::json!({
            "weak_enabled": false, "voice_std_db": 3.6, "voice_jitter_db": 2.0,
            "tone_purity": 0.95, "tone_flatness": 0.02
        }),
    );
    let mut out = Map::new();
    for (k, v) in m {
        let norm = normalize_record_filter(Some(&v), None);
        out.insert(k, serde_json::to_value(norm).unwrap_or(Value::Null));
    }
    Value::Object(out)
}

fn hann(n: usize) -> Vec<f32> {
    if n <= 1 {
        return vec![1.0; n.max(1)];
    }
    let denom = (n - 1) as f64;
    (0..n)
        .map(|k| (0.5 - 0.5 * (2.0 * std::f64::consts::PI * k as f64 / denom).cos()) as f32)
        .collect()
}

fn rfft(input: &[f32]) -> Vec<Complex32> {
    let n = input.len();
    if n == 0 {
        return Vec::new();
    }
    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(n);
    let mut buf: Vec<Complex32> = input.iter().map(|&x| Complex32::new(x, 0.0)).collect();
    fft.process(&mut buf);
    buf.truncate(n / 2 + 1);
    buf
}

/// numpy.percentile(values, q) with linear interpolation.
pub fn percentile(values: &[f64], q: f64) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    let mut v: Vec<f64> = values.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let pos = (v.len() as f64 - 1.0) * q / 100.0;
    let lo = pos.floor() as usize;
    let hi = pos.ceil() as usize;
    let frac = pos - lo as f64;
    if lo == hi {
        v[lo]
    } else {
        v[lo] * (1.0 - frac) + v[hi] * frac
    }
}

pub fn median(values: &[f64]) -> f64 {
    percentile(values, 50.0)
}

fn std_pop(vals: &[f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    let mean = vals.iter().sum::<f64>() / vals.len() as f64;
    let var = vals.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / vals.len() as f64;
    var.sqrt()
}

/// Return (rms, spectral_flatness, tonality, zcr, peak_fraction).
pub fn features_full(pcm: &[u8], max_samples: usize) -> (f64, f64, f64, f64, f64) {
    if pcm.len() < 128 {
        return (0.0, 1.0, 0.0, 1.0, 0.0);
    }
    let usable = pcm.len() - (pcm.len() & 1);
    let mut audio: Vec<f64> = pcm[..usable]
        .chunks_exact(2)
        .map(|c| i16::from_le_bytes([c[0], c[1]]) as f64)
        .collect();
    if max_samples > 0 && audio.len() > max_samples {
        audio.truncate(max_samples);
    }
    let n = audio.len();
    let mean = audio.iter().sum::<f64>() / n as f64;
    for a in audio.iter_mut() {
        *a -= mean;
    }
    let rms = (audio.iter().map(|v| v * v).sum::<f64>() / n as f64).sqrt();
    if rms < 1.0 {
        return (rms, 1.0, 0.0, 1.0, 0.0);
    }
    let crossings = audio
        .windows(2)
        .filter(|w| w[0] * w[1] < 0.0)
        .count();
    let zcr = crossings as f64 / (n as f64 - 1.0);

    let window = hann(n);
    let windowed: Vec<f32> = audio
        .iter()
        .zip(window.iter())
        .map(|(a, w)| (*a as f32) * *w)
        .collect();
    let spec = rfft(&windowed);
    if spec.len() <= 2 {
        return (rms, 1.0, 0.0, zcr, 0.0);
    }
    let power: Vec<f64> = spec[2..]
        .iter()
        .map(|c| (c.re as f64) * (c.re as f64) + (c.im as f64) * (c.im as f64))
        .collect();
    let total: f64 = power.iter().sum();
    let mean_p = total / power.len() as f64;
    if mean_p <= 0.0 || total <= 0.0 {
        return (rms, 1.0, 0.0, zcr, 0.0);
    }
    let log_mean = power
        .iter()
        .map(|p| (p + 1e-12).ln())
        .sum::<f64>()
        / power.len() as f64;
    let flatness = log_mean.exp() / mean_p;
    let mut peak = 0usize;
    for (i, p) in power.iter().enumerate() {
        if *p > power[peak] {
            peak = i;
        }
    }
    let tonality = power[peak] / total;
    let lo = peak.saturating_sub(TONE_PEAK_BINS);
    let hi = (peak + TONE_PEAK_BINS + 1).min(power.len());
    let peak_fraction = power[lo..hi].iter().sum::<f64>() / total;
    (rms, flatness, tonality, zcr, peak_fraction)
}

pub fn is_signal(kind: &str) -> bool {
    kind == "voice" || kind == "tone"
}

/// Streaming signal gate over short audio blocks.
pub struct AudioWindow {
    target: usize,
    env_frame: usize,
    env_maxlen: usize,
    env: VecDeque<f64>,
    env_acc: Vec<u8>,
    buf: Vec<u8>,
    kind: &'static str,
    env_std: Option<f64>,
    env_jitter: Option<f64>,
    voice_mod_share: Option<f64>,
    pub ready: bool,
    eval_step: usize,
    since_eval: usize,
    evaluated: bool,
    frame_win: Vec<f32>,
    band_bins: Vec<(usize, usize)>,
    peak_lo: usize,
    peak_hi: usize,
    band_db: VecDeque<Vec<f64>>,
    band_pf: VecDeque<f64>,
    comod_corr: Option<f64>,
    comod_share: Option<f64>,
    override_params: Option<RecordFilter>,
}

impl AudioWindow {
    pub fn new(sample_rate: u32) -> Self {
        let sr = sample_rate.max(4000);
        let target = ((sr as f64 * 100.0 / 1000.0) as usize * 2).max(256);
        let env_frame = ((sr as f64 * ENV_FRAME_MS / 1000.0) as usize * 2).max(128);
        let frame_samples = env_frame / 2;
        let frame_win = hann(frame_samples);
        let bin_hz = sr as f64 / frame_samples as f64;
        let bin = |hz: f64| -> usize {
            // numpy.searchsorted on freqs: first index with freq >= hz
            let mut idx = (hz / bin_hz).ceil() as isize;
            if idx < 0 {
                idx = 0;
            }
            let max_idx = frame_samples / 2 + 1;
            if idx as usize > max_idx {
                max_idx
            } else {
                idx as usize
            }
        };
        let mut band_bins = Vec::new();
        for (lo_hz, hi_hz) in COMD_BANDS_HZ {
            let lo = bin(lo_hz);
            let hi = bin(hi_hz).max(lo + 1);
            band_bins.push((lo, hi));
        }
        let peak_lo = bin(COMD_PEAK_LO_HZ);
        let peak_hi = bin(COMD_PEAK_HI_HZ).max(peak_lo + 1);
        Self {
            target,
            env_frame,
            env_maxlen: 105,
            env: VecDeque::with_capacity(105),
            env_acc: Vec::new(),
            buf: Vec::new(),
            kind: "silence",
            env_std: None,
            env_jitter: None,
            voice_mod_share: None,
            ready: false,
            eval_step: ((sr as f64 * 0.045) as usize * 2).max(1),
            since_eval: 0,
            evaluated: false,
            frame_win,
            band_bins,
            peak_lo,
            peak_hi,
            band_db: VecDeque::with_capacity(106),
            band_pf: VecDeque::with_capacity(106),
            comod_corr: None,
            comod_share: None,
            override_params: None,
        }
    }

    /// Optional per-channel filter override (e.g. SNR/mode-aware relaxation).
    pub fn set_override(&mut self, params: Option<RecordFilter>) {
        self.override_params = params;
    }

    pub fn reset(&mut self) {
        self.env.clear();
        self.env_acc.clear();
        self.buf.clear();
        self.band_db.clear();
        self.band_pf.clear();
        self.kind = "silence";
        self.env_std = None;
        self.env_jitter = None;
        self.voice_mod_share = None;
        self.comod_corr = None;
        self.comod_share = None;
        self.since_eval = 0;
        self.evaluated = false;
        self.ready = false;
    }

    pub fn kind(&self) -> &'static str {
        if self.ready {
            self.kind
        } else {
            "silence"
        }
    }

    fn push_envelope(&mut self, pcm: &[u8]) {
        self.env_acc.extend_from_slice(pcm);
        let frame = self.env_frame;
        while self.env_acc.len() >= frame {
            let raw: Vec<u8> = self.env_acc.drain(..frame).collect();
            let samples: Vec<f32> = raw
                .chunks_exact(2)
                .map(|c| i16::from_le_bytes([c[0], c[1]]) as f32)
                .collect();
            let rms = (samples.iter().map(|v| (*v as f64) * (*v as f64)).sum::<f64>()
                / samples.len().max(1) as f64)
                .sqrt();
            if rms < 1.0 {
                continue;
            }
            let db = 20.0 * (rms / 32768.0).log10();
            if db < ENV_ACTIVE_DB {
                continue;
            }
            if self.env.len() >= self.env_maxlen {
                self.env.pop_front();
            }
            self.env.push_back(db);
            let n = samples.len();
            let windowed: Vec<f32> = samples
                .iter()
                .zip(self.frame_win.iter())
                .map(|(s, w)| *s * *w)
                .collect();
            let spec = rfft(&windowed);
            let power: Vec<f64> = spec
                .iter()
                .map(|c| (c.re as f64) * (c.re as f64) + (c.im as f64) * (c.im as f64))
                .collect();
            let mut bands = Vec::with_capacity(self.band_bins.len());
            for (lo, hi) in &self.band_bins {
                let lo = (*lo).min(power.len());
                let hi = (*hi).min(power.len()).max(lo);
                let sum: f64 = power[lo..hi].iter().sum();
                bands.push(10.0 * (sum + 1e-9).log10());
            }
            if self.band_db.len() >= 105 {
                self.band_db.pop_front();
            }
            self.band_db.push_back(bands);
            let lo = self.peak_lo.min(power.len());
            let hi = self.peak_hi.min(power.len()).max(lo);
            let band = &power[lo..hi];
            let total: f64 = band.iter().sum::<f64>() + 1e-20;
            let mut peak = 0usize;
            for (i, p) in band.iter().enumerate() {
                if *p > band[peak] {
                    peak = i;
                }
            }
            let p_lo = peak.saturating_sub(COMD_PEAK_HALF_BINS);
            let p_hi = (peak + COMD_PEAK_HALF_BINS + 1).min(band.len());
            let pf = band[p_lo..p_hi].iter().sum::<f64>() / total;
            if self.band_pf.len() >= 105 {
                self.band_pf.pop_front();
            }
            self.band_pf.push_back(pf);
            let _ = n;
        }
    }

    fn weak_voice(&mut self, params: &RecordFilter, rms: f64) -> bool {
        self.comod_corr = None;
        self.comod_share = None;
        if params.weak_min_level_dbfs < 0.0 {
            let level_db = if rms > 0.0 {
                20.0 * (rms / 32768.0).log10()
            } else {
                -120.0
            };
            if level_db < params.weak_min_level_dbfs {
                return false;
            }
        }
        let n = ((params.weak_window_ms / ENV_FRAME_MS).round() as usize).max(10);
        if self.band_db.len() < n {
            return false;
        }
        // A level step inside the observation window (quiet carrier -> loud
        // static / noise) makes every sub-band jump together and yields a
        // near-perfect false co-modulation. Exclude such step windows.
        if self.env.len() >= 2 {
            let start = self.env.len().saturating_sub(n);
            let recent_env: Vec<f64> = self.env.iter().skip(start).cloned().collect();
            if recent_env.len() >= 2 {
                let max_diff = recent_env
                    .windows(2)
                    .map(|w| (w[1] - w[0]).abs())
                    .fold(0.0f64, f64::max);
                if max_diff > VOICE_STEP_DB {
                    return false;
                }
            }
        }
        // Faint speech under static still co-modulates at the syllable rate;
        // slow fading static (below ~2 Hz) is excluded without rejecting real
        // voice in noise.
        let weak_mod = self.envelope_mod_share(n);
        if weak_mod.map(|s| s < WEAK_MIN_MOD_SHARE).unwrap_or(true) {
            return false;
        }
        let total_pf = self.band_pf.len();
        let pf_tail: Vec<f64> = self.band_pf.iter().skip(total_pf - n).cloned().collect();
        if median(&pf_tail) >= params.weak_max_peak {
            return false;
        }
        let total_db = self.band_db.len();
        let x_rows: Vec<&Vec<f64>> = self.band_db.iter().skip(total_db - n).collect();
        let bands = x_rows[0].len();
        // time vector centred
        let mut t: Vec<f64> = (0..n).map(|i| i as f64).collect();
        let t_mean = t.iter().sum::<f64>() / n as f64;
        for v in t.iter_mut() {
            *v -= t_mean;
        }
        let tt: f64 = t.iter().map(|v| v * v).sum();
        // column means
        let mut col_mean = vec![0.0f64; bands];
        for row in &x_rows {
            for (j, val) in row.iter().enumerate() {
                col_mean[j] += val;
            }
        }
        for m in col_mean.iter_mut() {
            *m /= n as f64;
        }
        // residual: x - outer(t, slope) - mean
        let mut resid = vec![vec![0.0f64; bands]; n];
        for (i, row) in x_rows.iter().enumerate() {
            for j in 0..bands {
                let slope = {
                    let mut s = 0.0;
                    for k in 0..n {
                        s += t[k] * x_rows[k][j];
                    }
                    s / tt
                };
                resid[i][j] = row[j] - t[i] * slope - col_mean[j];
            }
        }
        let mut sd = vec![0.0f64; bands];
        for j in 0..bands {
            let mean = resid.iter().map(|r| r[j]).sum::<f64>() / n as f64;
            let var = resid
                .iter()
                .map(|r| (r[j] - mean) * (r[j] - mean))
                .sum::<f64>()
                / n as f64;
            sd[j] = var.sqrt();
        }
        let mean_sd = sd.iter().sum::<f64>() / bands as f64;
        if mean_sd < params.weak_min_std_db {
            return false;
        }
        // correlation matrix of normalized residuals
        let mut norm = vec![vec![0.0f64; bands]; n];
        for j in 0..bands {
            let denom = sd[j] + 1e-9;
            for i in 0..n {
                norm[i][j] = resid[i][j] / denom;
            }
        }
        let mut sum = 0.0;
        let mut cnt = 0usize;
        let mut share_cnt = 0usize;
        for a in 0..bands {
            for b in (a + 1)..bands {
                let mut c = 0.0;
                for i in 0..n {
                    c += norm[i][a] * norm[i][b];
                }
                c /= n as f64;
                sum += c;
                cnt += 1;
                if c >= COMD_PAIR_CORR {
                    share_cnt += 1;
                }
            }
        }
        if cnt == 0 {
            return false;
        }
        let corr = sum / cnt as f64;
        let share = share_cnt as f64 / cnt as f64;
        self.comod_corr = Some(corr);
        self.comod_share = Some(share);
        corr >= params.weak_min_corr && share >= params.weak_min_share
    }

    /// Syllable-rate share (2-8.5 Hz) of the detrended loudness envelope.
    fn envelope_mod_share(&self, frames: usize) -> Option<f64> {
        if frames < 6 || self.env.len() < frames {
            return None;
        }
        let total_env = self.env.len();
        let values: Vec<f64> = self.env.iter().skip(total_env - frames).cloned().collect();
        let n = frames as f64;
        let t: Vec<f64> = (0..frames).map(|i| i as f64).collect();
        let t_mean = t.iter().sum::<f64>() / n;
        let v_mean = values.iter().sum::<f64>() / n;
        let mut num = 0.0f64;
        let mut den = 0.0f64;
        for i in 0..frames {
            let dt = t[i] - t_mean;
            num += dt * (values[i] - v_mean);
            den += dt * dt;
        }
        let slope = if den > 0.0 { num / den } else { 0.0 };
        let intercept = v_mean - slope * t_mean;
        let detr: Vec<f32> = (0..frames)
            .map(|i| (values[i] - (slope * t[i] + intercept)) as f32)
            .collect();
        let win = hann(frames);
        let windowed: Vec<f32> = detr.iter().zip(win.iter()).map(|(v, w)| *v * *w).collect();
        let spec = rfft(&windowed);
        if spec.is_empty() {
            return Some(0.0);
        }
        // np.fft.rfftfreq(frames, ENV_FRAME_MS / 1000.0)
        let freq_step = 1.0 / (frames as f64 * (ENV_FRAME_MS / 1000.0));
        let mut total = 0.0f64;
        let mut syllable = 0.0f64;
        for (k, c) in spec.iter().enumerate() {
            let freq = k as f64 * freq_step;
            let p = (c.re as f64) * (c.re as f64) + (c.im as f64) * (c.im as f64);
            if (1.2..=20.0).contains(&freq) {
                total += p;
            }
            if (VOICE_MOD_RATE_LO..=8.5).contains(&freq) {
                syllable += p;
            }
        }
        if total <= 1e-12 {
            return Some(0.0);
        }
        Some(syllable / total)
    }

    fn evaluate(&mut self) -> &'static str {
        let params = self
            .override_params
            .clone()
            .unwrap_or_else(|| crate::config::global().record_filter());
        let (rms, flatness, _tonality, _zcr, pf) = features_full(&self.buf, 0);
        let wframes = ((params.voice_window_ms / ENV_FRAME_MS).round() as usize).max(ENV_MIN_FRAMES);
        let total = self.env.len();
        let tail: Vec<f64> = self
            .env
            .iter()
            .skip(total.saturating_sub(wframes))
            .cloned()
            .collect();
        self.env_std = None;
        self.env_jitter = None;
        self.voice_mod_share = None;
        if tail.len() >= ENV_MIN_FRAMES {
            // Split at a single large level step (quiet carrier -> loud static)
            // and keep the side that keeps modulating; with too few frames on
            // either side the window is not voice yet.
            let mut segment = tail.clone();
            if tail.len() >= 2 {
                let diffs: Vec<f64> = tail.windows(2).map(|w| (w[1] - w[0]).abs()).collect();
                let mut jump_idx = 0usize;
                let mut jump = diffs[0];
                for (i, d) in diffs.iter().enumerate() {
                    if *d > jump {
                        jump = *d;
                        jump_idx = i;
                    }
                }
                if jump > VOICE_STEP_DB {
                    let left: Vec<f64> = tail[..=jump_idx].to_vec();
                    let right: Vec<f64> = tail[jump_idx + 1..].to_vec();
                    let parts: Vec<Vec<f64>> = [left, right]
                        .into_iter()
                        .filter(|p| p.len() >= ENV_MIN_FRAMES)
                        .collect();
                    segment = if parts.is_empty() {
                        Vec::new()
                    } else {
                        let mut best = 0usize;
                        let mut best_std = std_pop(&parts[0]);
                        for (i, part) in parts.iter().enumerate().skip(1) {
                            let sd = std_pop(part);
                            if sd > best_std {
                                best_std = sd;
                                best = i;
                            }
                        }
                        parts.into_iter().nth(best).unwrap()
                    };
                }
            }
            if segment.len() >= ENV_MIN_FRAMES {
                self.env_std = Some(std_pop(&segment));
                let diffs: Vec<f64> = segment.windows(2).map(|w| w[1] - w[0]).collect();
                self.env_jitter = Some(std_pop(&diffs));
            }
        }
        if rms < SILENCE_RMS {
            self.comod_corr = None;
            self.comod_share = None;
            return "silence";
        }
        if params.tone_enabled && pf >= params.tone_purity && flatness <= params.tone_flatness {
            return "tone";
        }
        self.voice_mod_share = self.envelope_mod_share(VOICE_MOD_FRAMES);
        let voice_enabled = params.voice_enabled;
        let voice_mod = self.voice_mod_share;
        let harmonic_sustained = voice_enabled
            && flatness <= VOICE_HARMONIC_MAX_FLATNESS
            && self.env_std.map(|v| v >= VOICE_HARMONIC_MIN_STD_DB).unwrap_or(false)
            && self.env_jitter.map(|v| v >= VOICE_HARMONIC_MIN_JITTER_DB).unwrap_or(false)
            && voice_mod.map(|v| v >= VOICE_HARMONIC_MIN_MOD_SHARE).unwrap_or(false)
            && pf >= VOICE_HARMONIC_MIN_PEAK_SHARE
            && pf <= VOICE_HARMONIC_MAX_PEAK_SHARE;
        let envelope_modulated = tail.len() >= ENV_MIN_FRAMES
            && self.env_std.map(|v| v >= params.voice_std_db).unwrap_or(false)
            && self.env_jitter.map(|v| v >= params.voice_jitter_db).unwrap_or(false);
        if envelope_modulated {
            // Strong loudness swings require a speech/music-like spectrum and
            // syllable rhythm; flickering static/buzz must not fall through.
            if voice_enabled
                && flatness <= VOICE_MAX_FLATNESS
                && voice_mod.map(|v| v >= VOICE_MIN_MOD_SHARE).unwrap_or(false)
            {
                return "voice";
            }
            if harmonic_sustained {
                return "voice";
            }
            self.comod_corr = None;
            self.comod_share = None;
            return "noise";
        }
        if harmonic_sustained {
            return "voice";
        }
        if params.weak_enabled && self.weak_voice(&params, rms) {
            return "voice";
        }
        "noise"
    }

    pub fn push(&mut self, pcm: &[u8]) -> &'static str {
        if pcm.is_empty() {
            return self.kind();
        }
        self.push_envelope(pcm);
        self.buf.extend_from_slice(pcm);
        if self.buf.len() >= self.target {
            let excess = self.buf.len() - self.target;
            if excess > 0 {
                self.buf.drain(..excess);
            }
            self.ready = true;
            self.since_eval += pcm.len();
            if !self.evaluated || self.since_eval >= self.eval_step {
                self.since_eval = 0;
                self.evaluated = true;
                self.kind = self.evaluate();
            }
        }
        self.kind()
    }
}
