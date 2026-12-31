// SPDX-License-Identifier: GPL-3.0-or-later
//! RTL-SDR backend speaking the rtl_tcp protocol (port of tuners/rtltcp.py).
//! Raw cu8 IQ arrives over TCP; decimation, channel/audio filtering, demodulation
//! and the Welch panorama are implemented in pure Rust.
use super::base::{
    default_bandwidth, is_digital, now_ts, parse_option_bool, parse_option_i64,
    AudioChunk, GainProfile, SdrDevice, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
use serde_json::{json, Value};
use crate::analysis::percentile;
use crate::models::SdrInfo;
use async_trait::async_trait;
use num_complex::Complex32;
use std::collections::HashMap;
use std::ffi::{c_char, c_int, c_long, c_void, CStr, CString};
use std::f64::consts::PI;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use std::path::{Path, PathBuf};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

const OUT_SR: f64 = 16_000.0;
const DEMOD_SR: f64 = 240_000.0;
const WFM_DEVIATION: f64 = 75_000.0;
const DEEMPH_TAU: f64 = 50e-6;
const MAX_SAMPLE_RATE: u32 = 3_200_000;
const DECIM_TAPS_PER_PHASE: usize = 56;
const SPECTRUM_SEGMENTS: usize = 8;
const FAST_DECIM_MIN_SR: f64 = 4_000_000.0;
const FAST_DECIM_STOP_DB: f64 = 70.0;
const FAST_DECIM_FC: f64 = 105_000.0;

fn kaiser(n: usize, beta: f64) -> Vec<f64> {
    fn i0(x: f64) -> f64 {
        let mut sum = 1.0;
        let mut term = 1.0;
        for k in 1..60 {
            term *= (x / (2.0 * k as f64)).powi(2);
            sum += term;
            if term < 1e-16 * sum {
                break;
            }
        }
        sum
    }
    if n <= 1 {
        return vec![1.0; n];
    }
    let denom = i0(beta);
    (0..n)
        .map(|k| {
            let x = 2.0 * k as f64 / (n as f64 - 1.0) - 1.0;
            i0(beta * (1.0 - x * x).max(0.0).sqrt()) / denom
        })
        .collect()
}

fn sinc(x: f64) -> f64 {
    if x.abs() < 1e-12 {
        1.0
    } else {
        (PI * x).sin() / (PI * x)
    }
}

fn window_values(name: &str, n: usize) -> Vec<f64> {
    if n <= 1 {
        return vec![1.0; n.max(1)];
    }
    let name = name.trim().to_lowercase();
    if name == "none" {
        return vec![1.0; n];
    }
    let x = |k: usize| 2.0 * PI * k as f64 / (n as f64 - 1.0);
    match name.as_str() {
        "hamming" => (0..n).map(|k| 0.54 - 0.46 * x(k).cos()).collect(),
        "hann" => (0..n).map(|k| 0.5 - 0.5 * x(k).cos()).collect(),
        "blackman" => (0..n).map(|k| 0.42 - 0.5 * x(k).cos() + 0.08 * (2.0 * x(k)).cos()).collect(),
        "blackman-harris-7" => {
            let coeffs = [0.27105140069342, 0.43329793923448, 0.21812299954311, 0.06592544638803, 0.01081174209837, 0.00077658482522, 0.00001388721735];
            (0..n)
                .map(|k| {
                    let xx = x(k);
                    let mut w = coeffs[0];
                    for (i, c) in coeffs.iter().enumerate().skip(1) {
                        w += if i % 2 == 1 { -c } else { *c } * (i as f64 * xx).cos();
                    }
                    w
                })
                .collect()
        }
        _ => (0..n)
            .map(|k| {
                let xx = x(k);
                0.35875 - 0.48829 * xx.cos() + 0.14128 * (2.0 * xx).cos() - 0.01168 * (3.0 * xx).cos()
            })
            .collect(),
    }
}

fn rolling_minmax(values: &[f32], window: usize, want_max: bool) -> Vec<f32> {
    let n = values.len();
    let pad = window / 2;
    let mut out = vec![0.0f32; n];
    for i in 0..n {
        let lo = i.saturating_sub(pad);
        let hi = (i + pad + 1).min(n);
        let mut m = values[lo];
        for v in &values[lo + 1..hi] {
            if want_max {
                if *v > m {
                    m = *v;
                }
            } else if *v < m {
                m = *v;
            }
        }
        out[i] = m;
    }
    out
}

fn flatten_baseline(db: &[f32]) -> Vec<f32> {
    let n = db.len();
    if n < 8 {
        return db.to_vec();
    }
    let mut window = ((n / 8) | 1).max(5);
    window = window.min(if n % 2 == 1 { n } else { n - 1 });
    if window < 3 {
        return db.to_vec();
    }
    let low = rolling_minmax(db, window, false);
    rolling_minmax(&low, window, true)
}

fn fftshift_psd(iq: &[Complex32], n: usize) -> Option<Vec<f64>> {
    if iq.len() < n || n == 0 {
        return None;
    }
    let segments = (iq.len() / n).min(SPECTRUM_SEGMENTS);
    let win = super::fastdecim::cached_hanning(n);
    let cg: f64 = win.iter().sum::<f64>() / n as f64;
    let fft = super::fastdecim::cached_fft_plan(n);
    let mut psd = vec![0.0f64; n];
    let mut buf = vec![Complex32::new(0.0, 0.0); n];
    for seg in 0..segments {
        let data = &iq[seg * n..(seg + 1) * n];
        for k in 0..n {
            buf[k] = data[k] * win[k] as f32;
        }
        fft.process(&mut buf);
        let scale = (n as f64) * cg;
        for k in 0..n {
            let j = (k + n / 2) % n;
            let amp = (buf[k].norm() as f64) / scale;
            psd[j] += amp * amp;
        }
    }
    for v in psd.iter_mut() {
        *v /= segments as f64;
    }
    Some(psd)
}

fn percentile_f32(values: &[f64], q: f64) -> f64 {
    percentile(values, q)
}

/// Convert interleaved offset-binary cu8 IQ bytes to complex64 in +-1.
pub(crate) fn parse_cu8_iq(raw: &[u8]) -> Vec<Complex32> {
    let n_samples = raw.len() / 2;
    let mut iq: Vec<Complex32> = Vec::with_capacity(n_samples);
    for c in raw[..n_samples * 2].chunks_exact(2) {
        let re = (c[0] as f32 - 127.5) / 127.5;
        let im = (c[1] as f32 - 127.5) / 127.5;
        iq.push(Complex32::new(re, im));
    }
    iq
}

struct Conn {
    stream: TcpStream,
}

pub(crate) struct Dsp {
    pub(crate) sample_rate: u32,
    pub(crate) freq: u64,
    pub(crate) mode: String,
    pub(crate) offset_hz: i64,
    pub(crate) bandwidth: Option<u32>,
    pub(crate) bins: usize,
    pub(crate) wf_avg: u32,
    pub(crate) wf_flatten: bool,
    pub(crate) filter_window: String,
    pub(crate) filter_order: i64,
    pub(crate) filter_audio: bool,
    pub(crate) deemph: f64,
    pub(crate) mix_phase: f64,
    pub(crate) iq_tail: Vec<Complex32>,
    pub(crate) decim_tail: Vec<Complex32>,
    pub(crate) base_tail: Vec<f32>,
    pub(crate) audio_tail: Vec<f32>,
    pub(crate) decim_pos: u64,
    pub(crate) fused_tail: Vec<f32>,
    pub(crate) fused_pos: u64,
    pub(crate) avg_psd: Option<Vec<f64>>,
    pub(crate) filter_cache: HashMap<(i64, i64, i64, String), Vec<f32>>,
    pub(crate) audio_cache: HashMap<(i64, i64), Vec<f32>>,
    pub(crate) decim_phases: HashMap<usize, Vec<Vec<f32>>>,
    pub(crate) fast_key: Option<(f64, usize, f64, f64)>,
    pub(crate) fast_stages: Vec<FastStage>,
    pub(crate) last_spectrum_emit: Option<Instant>,
    pub(crate) spectrum_min_interval: f64,
    pub(crate) spectrum_chunk_index: usize,
    pub(crate) spectrum_emit_every: usize,
    pub(crate) last_noise_db: Option<f64>,
    /// "full" (audio + spectrum), "spectrum" (PSD only) or "skip".
    /// Only the direct librtlsdr backend changes this; rtl_tcp keeps "full".
    pub(crate) compute_mode: String,
    /// Populate `AudioChunk.psd_db`/`psd_span_hz` (direct librtlsdr backend);
    /// rtl_tcp keeps its historical chunk shape.
    pub(crate) emit_psd_db: bool,
    /// Input IQ normalization: raw blocks converted to Complex32 are divided
    /// by this in the demodulator (Fobos attaches 8192-scaled counts).
    pub(crate) input_iq_scale: f64,
}

impl Dsp {
    pub(crate) fn effective_bandwidth(&self) -> u32 {
        self.bandwidth.unwrap_or_else(|| default_bandwidth(&self.mode))
    }
    pub(crate) fn effective_order(&self) -> usize {
        let mut order = self.filter_order;
        if order <= 0 {
            order = if self.mode == "wfm" { 250 } else { 1000 };
        }
        order.clamp(31, 4096) as usize
    }
    pub(crate) fn reset_filters(&mut self) {
        self.avg_psd = None;
    }
    pub(crate) fn reset_tails(&mut self) {
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.base_tail.clear();
        self.audio_tail.clear();
        self.fused_tail.clear();
        self.fused_pos = 0;
        self.mix_phase = 0.0;
        for stage in self.fast_stages.iter_mut() {
            stage.reset();
        }
    }
    fn filter_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(500.0).min(rate * 0.45);
        let order = self.effective_order();
        let window = self.filter_window.clone();
        let key = ((cutoff / 50.0).round() as i64, rate.round() as i64, order as i64, window.clone());
        if let Some(t) = self.filter_cache.get(&key) {
            return t.clone();
        }
        let fc = key.0 as f64 * 50.0 / rate;
        let n = order;
        let w = window_values(&window, n);
        let mut taps: Vec<f32> = (0..n)
            .map(|i| (2.0 * fc * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0)) * w[i]) as f32)
            .collect();
        let sum: f64 = taps.iter().map(|t| *t as f64).sum();
        let sum = if sum.abs() < 1e-12 { 1e-12 } else { sum };
        for t in taps.iter_mut() {
            *t = (*t as f64 / sum) as f32;
        }
        if self.filter_cache.len() > 64 {
            self.filter_cache.clear();
        }
        self.filter_cache.insert(key, taps.clone());
        taps
    }
    fn audio_taps(&mut self, cutoff_hz: f64, rate: f64) -> Vec<f32> {
        let cutoff = cutoff_hz.max(300.0).min(rate * 0.45);
        let key = ((cutoff / 50.0).round() as i64, rate.round() as i64);
        if let Some(t) = self.audio_cache.get(&key) {
            return t.clone();
        }
        let fc = key.0 as f64 * 50.0 / rate;
        let n = 1024usize;
        let w = window_values("blackman-harris-4", n);
        let mut taps: Vec<f32> = (0..n)
            .map(|i| (2.0 * fc * sinc(2.0 * fc * (i as f64 - (n as f64 - 1.0) / 2.0)) * w[i]) as f32)
            .collect();
        let sum: f64 = taps.iter().map(|t| *t as f64).sum();
        let sum = if sum.abs() < 1e-12 { 1e-12 } else { sum };
        for t in taps.iter_mut() {
            *t = (*t as f64 / sum) as f32;
        }
        if self.audio_cache.len() > 32 {
            self.audio_cache.clear();
        }
        self.audio_cache.insert(key, taps.clone());
        taps
    }
}

const CMD_SET_FREQ: u8 = 0x01;
const CMD_SET_SAMPLE_RATE: u8 = 0x02;
const CMD_SET_GAIN_MODE: u8 = 0x03;
const CMD_SET_GAIN: u8 = 0x04;
const CMD_SET_PPM: u8 = 0x05;
const CMD_SET_AGC_MODE: u8 = 0x08;
const CMD_SET_DIRECT_SAMPLING: u8 = 0x09;
const CMD_SET_OFFSET_TUNING: u8 = 0x0A;
const CMD_SET_BIAS_TEE: u8 = 0x0E;

pub(crate) use super::fastdecim::{split_fast_decim, FastStage};

fn choose_ratio(sr: f64) -> usize {
    let base_ratio = (sr / DEMOD_SR).round().max(1.0) as i64;
    let mut candidates: Vec<i64> = ((base_ratio - 3).max(1)..=base_ratio + 3).collect();
    let low_ratio = (sr / 400_000.0).ceil().max(1.0) as i64;
    let high_ratio = (sr / 200_000.0).floor() as i64;
    if high_ratio - low_ratio <= 256 && high_ratio >= low_ratio {
        for c in low_ratio..=high_ratio {
            if !candidates.contains(&c) {
                candidates.push(c);
            }
        }
    }
    let mut best: Option<(f64, i64)> = None;
    for c in candidates {
        let work = sr / c as f64;
        if !(200_000.0..=400_000.0).contains(&work) {
            continue;
        }
        let steps = (work / OUT_SR).round();
        if steps < 1.0 || (work / steps - OUT_SR).abs() >= 1e-3 {
            continue;
        }
        let mut distance = (c - base_ratio).abs() as f64;
        if c > base_ratio + 3 || c < base_ratio - 3 {
            distance = 1000.0 + (work - DEMOD_SR).abs();
        }
        if best.map(|b| distance < b.0).unwrap_or(true) {
            best = Some((distance, c));
        }
    }
    best.map(|b| b.1).unwrap_or(base_ratio) as usize
}

fn mix_residual(buf: &mut [Complex32], first_rate: f64, offset: f64, phase: &mut f64) {
    let res_hz = ((offset + first_rate / 2.0) % first_rate) - first_rate / 2.0;
    if res_hz.abs() < 1e-6 || buf.is_empty() {
        return;
    }
    let delta = -2.0 * PI * res_hz / first_rate;
    let start = *phase;
    let (sd, cd) = delta.sin_cos();
    let (mut sr, mut si) = start.sin_cos();
    for x in buf.iter_mut() {
        let (xr, xi) = (x.re as f64, x.im as f64);
        x.re = (xr * sr - xi * si) as f32;
        x.im = (xr * si + xi * sr) as f32;
        let nr = sr * cd - si * sd;
        let ni = sr * sd + si * cd;
        sr = nr;
        si = ni;
    }
    let mut end = (start + delta * buf.len() as f64) % (2.0 * PI);
    if end < 0.0 {
        end += 2.0 * PI;
    }
    *phase = end;
}

fn mix_iq(iq: &mut [Complex32], sr: f64, offset: f64, phase: &mut f64) {
    if offset == 0.0 || iq.is_empty() {
        return;
    }
    let delta = -2.0 * PI * offset / sr;
    let (sd, cd) = delta.sin_cos();
    let (mut sr_, mut si_) = phase.sin_cos();
    for x in iq.iter_mut() {
        let (xr, xi) = (x.re as f64, x.im as f64);
        x.re = (xr * sr_ - xi * si_) as f32;
        x.im = (xr * si_ + xi * sr_) as f32;
        let nr = sr_ * cd - si_ * sd;
        let ni = sr_ * sd + si_ * cd;
        sr_ = nr;
        si_ = ni;
    }
    let mut end = (*phase + delta * iq.len() as f64) % (2.0 * PI);
    if end < 0.0 {
        end += 2.0 * PI;
    }
    *phase = end;
}

fn fir_complex_valid(tail: &mut Vec<Complex32>, taps_rev: &[f32], input: &[Complex32]) -> Vec<Complex32> {
    super::fastdecim::fir_complex_real_valid(tail, taps_rev, input)
}

fn fir_real_valid(tail: &mut Vec<f32>, taps_rev: &[f32], input: &[f32]) -> Vec<f32> {
    let order = taps_rev.len();
    if input.is_empty() {
        return Vec::new();
    }
    if tail.len() != order - 1 {
        *tail = vec![0.0f32; order - 1];
    }
    let mut buf = Vec::with_capacity(tail.len() + input.len());
    buf.extend_from_slice(tail);
    buf.extend_from_slice(input);
    let mut out = Vec::with_capacity(input.len());
    for n in 0..input.len() {
        let mut s = 0.0f32;
        let win = &buf[n..n + order];
        for (k, c) in taps_rev.iter().enumerate() {
            s += win[k] * c;
        }
        out.push(s);
    }
    let start = buf.len() - (order - 1);
    *tail = buf[start..].to_vec();
    out
}

impl Dsp {
    pub(crate) fn new(sample_rate: u32) -> Self {
        Self {
            sample_rate,
            freq: 0,
            mode: "nfm".into(),
            offset_hz: 0,
            bandwidth: None,
            bins: 1024,
            wf_avg: 2,
            wf_flatten: false,
            filter_window: "blackman-harris-4".into(),
            filter_order: 0,
            filter_audio: true,
            deemph: 0.0,
            mix_phase: 0.0,
            iq_tail: Vec::new(),
            decim_tail: Vec::new(),
            base_tail: Vec::new(),
            audio_tail: Vec::new(),
            decim_pos: 0,
            fused_tail: Vec::new(),
            fused_pos: 0,
            avg_psd: None,
            filter_cache: HashMap::new(),
            audio_cache: HashMap::new(),
            decim_phases: HashMap::new(),
            fast_key: None,
            fast_stages: Vec::new(),
            last_spectrum_emit: None,
            spectrum_min_interval: 0.0,
            spectrum_chunk_index: 0,
            spectrum_emit_every: 1,
            last_noise_db: None,
            compute_mode: "full".into(),
            emit_psd_db: false,
            input_iq_scale: 1.0,
        }
    }

    fn decimate(&mut self, iq: &[Complex32], offset: f64, want_spectrum_shift: Option<(f64, f64)>) -> (Vec<Complex32>, f64) {
        let sr = self.sample_rate as f64;
        let ratio = choose_ratio(sr);
        if ratio <= 1 {
            return (iq.to_vec(), sr);
        }
        if sr >= FAST_DECIM_MIN_SR {
            let fc = FAST_DECIM_FC.min((sr / ratio as f64) * 0.45);
            let key = (sr, ratio, fc, offset);
            if self.fast_key != Some(key) || self.fast_stages.is_empty() {
                let split = split_fast_decim(sr, ratio, fc);
                let mut stage_sr = sr;
                let mut stages = Vec::new();
                for (i, (factor, _h, _tpp)) in split.into_iter().enumerate() {
                    stages.push(FastStage::new(stage_sr, factor, fc, if i == 0 { offset } else { 0.0 }));
                    stage_sr /= factor as f64;
                }
                self.fast_stages = stages;
                self.fast_key = Some(key);
            }
            let _t_fast = crate::prof::Timer::start(crate::prof::WB_FASTDECIM);
            let mut out: Vec<Complex32> = Vec::new();
            let mut first_rate = sr;
            let mut first = true;
            for (i, stage) in self.fast_stages.iter_mut().enumerate() {
                let next = stage.process(if first { iq } else { &out });
                first = false;
                out = next;
                if i == 0 {
                    first_rate /= stage.factor() as f64;
                    if offset != 0.0 {
                        mix_residual(&mut out, first_rate, offset, &mut self.mix_phase);
                    }
                }
            }
            let _ = want_spectrum_shift;
            return (out, sr / ratio as f64);
        }
        let phases = self.decim_phases.entry(ratio).or_insert_with(|| {
            let cutoff = 105_000.0f64.min((sr / ratio as f64) * 0.45);
            let fc = cutoff / sr;
            let length = ratio * DECIM_TAPS_PER_PHASE;
            let w = kaiser(length, 9.0);
            let mut h: Vec<f64> = (0..length)
                .map(|i| 2.0 * fc * sinc(2.0 * fc * (i as f64 - (length as f64 - 1.0) / 2.0)) * w[i])
                .collect();
            let sum: f64 = h.iter().sum();
            for v in h.iter_mut() {
                *v /= sum;
            }
            (0..ratio).map(|p| h[p..].iter().step_by(ratio).map(|v| *v as f32).collect()).collect()
        });
        let total_taps = ratio * phases.iter().map(|p| p.len()).max().unwrap_or(0);
        let mut buf = Vec::with_capacity(self.decim_tail.len() + iq.len());
        buf.extend_from_slice(&self.decim_tail);
        buf.extend_from_slice(&iq);
        let out_len = iq.len() / ratio;
        let mut out = Vec::with_capacity(out_len);
        for n in 0..out_len {
            let mut re = 0.0f32;
            let mut im = 0.0f32;
            for (p, hp) in phases.iter().enumerate() {
                let base = ratio * n + p;
                for (k, c) in hp.iter().enumerate() {
                    let idx = base + ratio * k;
                    if idx < buf.len() {
                        re += buf[idx].re * c;
                        im += buf[idx].im * c;
                    }
                }
            }
            out.push(Complex32::new(re, im));
        }
        let keep = total_taps.saturating_sub(1);
        let start = buf.len().saturating_sub(keep);
        self.decim_tail = buf[start..].to_vec();
        (out, sr / ratio as f64)
    }

    fn downconvert_decimate(&mut self, iq: &[Complex32]) -> (Vec<Complex32>, f64) {
        let sr = self.sample_rate as f64;
        let offset = self.offset_hz as f64;
        let (mut out, rate) = if sr < FAST_DECIM_MIN_SR || offset == 0.0 {
            if offset != 0.0 {
                let mut data = iq.to_vec();
                mix_iq(&mut data, sr, offset, &mut self.mix_phase);
                self.decimate(&data, 0.0, None)
            } else {
                self.decimate(iq, 0.0, None)
            }
        } else {
            self.decimate(iq, offset, None)
        };
        let scale = if self.input_iq_scale.is_finite() && self.input_iq_scale != 0.0 {
            self.input_iq_scale
        } else {
            1.0
        };
        if scale != 1.0 {
            let inv = (1.0 / scale) as f32;
            for c in out.iter_mut() {
                c.re *= inv;
                c.im *= inv;
            }
        }
        (out, rate)
    }

    pub(crate) fn spectrum(&mut self, iq: &[Complex32]) -> (Vec<u8>, Option<f64>, Option<Vec<f32>>) {
        let n = self.bins;
        let Some(mut psd) = fftshift_psd(iq, n) else { return (Vec::new(), None, None) };
        let segments = (iq.len() / n).min(SPECTRUM_SEGMENTS);
        let win = super::fastdecim::cached_hanning(n);
        let cg = win.iter().sum::<f64>() / n as f64;
        let noise_db;
        {
            let p_low = percentile_f32(&psd, 3.0);
            let noise_factor = win.iter().map(|w| w * w).sum::<f64>() / n as f64 / (cg * cg);
            let bandwidth = self.effective_bandwidth() as f64;
            let df = (2.0 * segments as f64).max(2.0);
            let z_low = -1.8807936081512509;
            let base_q = 1.0 - 2.0 / (9.0 * df) + z_low * (2.0 / (9.0 * df)).sqrt();
            let q_low = df * base_q * base_q * base_q;
            let noise_mean_bin = p_low * (df / q_low.max(1e-9));
            let noise_power = noise_mean_bin * (bandwidth * n as f64 / self.sample_rate as f64) / noise_factor.max(1e-9);
            noise_db = Some(10.0 * (noise_power + 1e-18).log10());
        }
        let avg = self.wf_avg.max(1);
        let disp: Vec<f64> = if avg > 1 {
            match self.avg_psd.as_mut() {
                Some(a) if a.len() == n => {
                    for (x, p) in a.iter_mut().zip(psd.iter()) {
                        *x += (*p - *x) / avg as f64;
                    }
                    a.clone()
                }
                _ => {
                    self.avg_psd = Some(psd.clone());
                    psd.clone()
                }
            }
        } else {
            self.avg_psd = None;
            psd.clone()
        };
        let db: Vec<f32> = disp.iter().map(|p| (10.0 * (p + 1e-18).log10()) as f32).collect();
        let rel: Vec<f32> = if self.wf_flatten {
            let base = flatten_baseline(&db);
            let mut r: Vec<f32> = db.iter().zip(base.iter()).map(|(a, b)| a - b).collect();
            let med = percentile(&r.iter().map(|v| *v as f64).collect::<Vec<_>>(), 50.0) as f32;
            for v in r.iter_mut() {
                *v -= med;
            }
            r
        } else {
            let med = percentile(&db.iter().map(|v| *v as f64).collect::<Vec<_>>(), 50.0) as f32;
            db.iter().map(|v| *v - med).collect()
        };
        let span = (SPECTRUM_HI_DB - SPECTRUM_LO_DB) as f32;
        let pano: Vec<u8> = rel
            .iter()
            .map(|r| (((*r - SPECTRUM_LO_DB as f32) / span) * 255.0).clamp(0.0, 255.0) as u8)
            .collect();
        let _ = &mut psd;
        (pano, noise_db, Some(db))
    }

    /// Parse one interleaved cu8 IQ block into normalized complex samples.
    pub(crate) fn demod(&mut self, raw: &[u8]) -> AudioChunk {
        if self.compute_mode == "skip" {
            return AudioChunk { pcm: Vec::new(), rssi: -100.0, ts: now_ts(), ..Default::default() };
        }
        let iq = parse_cu8_iq(raw);
        self.demod_iq_owned(&iq, true, true)
    }

    /// Demodulate one shared/baseband IQ block (port of `_demod_iq`).
    /// `compute_spectrum=false` skips the panorama/PSD work for virtual
    /// wideband channels.  Borrows the shared block (no per-channel copy).
    pub(crate) fn demod_iq(
        &mut self,
        iq: &[Complex32],
        compute_spectrum: bool,
        include_raw_iq: bool,
    ) -> AudioChunk {
        if self.compute_mode == "skip" {
            return AudioChunk { pcm: Vec::new(), rssi: -100.0, ts: now_ts(), ..Default::default() };
        }
        self.demod_iq_owned(iq, compute_spectrum, include_raw_iq)
    }

    fn demod_iq_owned(
        &mut self,
        iq: &[Complex32],
        compute_spectrum: bool,
        include_raw_iq: bool,
    ) -> AudioChunk {
        let sr = self.sample_rate as f64;
        // spectrum gating
        let mut spectrum: Vec<u8> = Vec::new();
        let mut noise_db: Option<f64> = None;
        let mut psd_db_raw: Option<Vec<f32>> = None;
        if compute_spectrum {
            let mut due = true;
            if self.spectrum_emit_every > 1 {
                due = self.spectrum_chunk_index % self.spectrum_emit_every == 0;
                self.spectrum_chunk_index = (self.spectrum_chunk_index + 1) % self.spectrum_emit_every;
            }
            if due && self.spectrum_min_interval > 0.0 {
                if let Some(last) = self.last_spectrum_emit {
                    if last.elapsed().as_secs_f64() < self.spectrum_min_interval {
                        due = false;
                    } else {
                        self.last_spectrum_emit = Some(Instant::now());
                    }
                } else {
                    self.last_spectrum_emit = Some(Instant::now());
                }
            } else if due {
                self.last_spectrum_emit = Some(Instant::now());
            }
            if due {
                let (pano, nd, pd) = self.spectrum(iq);
                spectrum = pano;
                noise_db = nd;
                psd_db_raw = pd;
                self.last_noise_db = noise_db;
            } else {
                noise_db = self.last_noise_db;
            }
        }
        let psd_db = if self.emit_psd_db { psd_db_raw } else { None };
        let psd_span_hz = if self.emit_psd_db { sr } else { 0.0 };
        if self.compute_mode == "spectrum" {
            let power = if iq.is_empty() {
                0.0
            } else {
                iq.iter().map(|c| (c.re * c.re + c.im * c.im) as f64).sum::<f64>() / iq.len() as f64
            };
            let rssi = 10.0 * (power + 1e-12).log10();
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts: now_ts(),
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins: 0,
                spectrum_span_hz: sr,
                noise_db,
                psd_db: psd_db.clone(),
                psd_span_hz,
                raw_iq: if include_raw_iq {
                    Some(std::sync::Arc::new(iq.to_vec()))
                } else {
                    None
                },
                raw_iq_scale: 1.0,
                ..Default::default()
            };
        }

        let (mut iq_dec, work_rate) = self.downconvert_decimate(iq);
        let bandwidth = self.effective_bandwidth();
        let cutoff = bandwidth as f64 / 2.0;
        if cutoff < work_rate * 0.44 {
            let taps = self.filter_taps(cutoff, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            let _t_fir = crate::prof::Timer::start(crate::prof::WB_FIR);
            iq_dec = fir_complex_valid(&mut self.iq_tail, &taps_rev, &iq_dec);
        }
        let power = if iq_dec.is_empty() {
            0.0
        } else {
            iq_dec.iter().map(|c| c.re * c.re + c.im * c.im).sum::<f32>() as f64 / iq_dec.len() as f64
        };
        let rssi = 10.0 * (power + 1e-12).log10();
        let ts = now_ts();
        if is_digital(&self.mode) {
            let disc = self.discriminator_pcm(&iq_dec, work_rate);
            return AudioChunk {
                pcm: Vec::new(),
                rssi,
                ts,
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins: 0,
                spectrum_span_hz: sr,
                noise_db,
                psd_db: psd_db.clone(),
                psd_span_hz,
                digital_pcm: Some(disc),
                digital_mode: Some(self.mode.clone()),
                ..Default::default()
            };
        }
        let n = iq_dec.len();
        let mut base: Vec<f32> = Vec::with_capacity(n.saturating_sub(1));
        match self.mode.as_str() {
            "wfm" => {
                let scale = (work_rate / (2.0 * PI * WFM_DEVIATION)) as f32;
                for i in 0..n.saturating_sub(1) {
                    let d = iq_dec[i + 1] * iq_dec[i].conj();
                    base.push(d.im.atan2(d.re) * scale);
                }
            }
            "am" => {
                for c in &iq_dec {
                    base.push(c.norm());
                }
                if !base.is_empty() {
                    let mean = base.iter().sum::<f32>() / base.len() as f32;
                    for v in base.iter_mut() {
                        *v -= mean;
                    }
                }
            }
            _ => {
                let scale = 2.0f32 / std::f32::consts::PI;
                for i in 0..n.saturating_sub(1) {
                    let d = iq_dec[i + 1] * iq_dec[i].conj();
                    base.push(d.im.atan2(d.re) * scale);
                }
            }
        }
        let decim = ((work_rate / OUT_SR).round() as usize).max(1);
        let mut audio: Vec<f32>;
        if self.filter_audio && !base.is_empty() && base.len() + self.audio_tail.len() >= decim {
            let acut = (bandwidth as f64 * 0.45).clamp(2700.0, 7200.0);
            let taps = self.audio_taps(acut, work_rate);
            let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
            let order = taps_rev.len();
            if self.fused_tail.len() != order - 1 {
                self.fused_tail = vec![0.0f32; order - 1];
            }
            let mut buf = Vec::with_capacity(self.fused_tail.len() + base.len());
            buf.extend_from_slice(&self.fused_tail);
            buf.extend_from_slice(&base);
            let start_pos = self.fused_pos;
            audio = Vec::new();
            for j in 0..base.len() {
                let g = start_pos + j as u64;
                if g % decim as u64 == 0 && j + order <= buf.len() {
                    let mut s = 0.0f32;
                    let win = &buf[j..j + order];
                    for (k, c) in taps_rev.iter().enumerate() {
                        s += win[k] * c;
                    }
                    audio.push(s);
                }
            }
            let keep = order - 1;
            let st = buf.len().saturating_sub(keep);
            self.fused_tail = buf[st..].to_vec();
            self.fused_pos = start_pos + base.len() as u64;
            // when the filter history restarts, discard fused state in reset
        } else {
            if self.filter_audio && !base.is_empty() {
                let acut = (bandwidth as f64 * 0.45).clamp(2700.0, 7200.0);
                let taps = self.audio_taps(acut, work_rate);
                let taps_rev: Vec<f32> = taps.iter().rev().cloned().collect();
                base = fir_real_valid(&mut self.audio_tail, &taps_rev, &base);
            }
            let mut full = std::mem::take(&mut self.base_tail);
            full.extend_from_slice(&base);
            let take = (full.len() / decim) * decim;
            audio = full[..take].iter().step_by(decim).cloned().collect();
            self.base_tail = full[take..].to_vec();
        }
        if audio.is_empty() {
            return AudioChunk {
                pcm: Vec::new(), rssi, ts,
                spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
                spectrum_bins: 0, spectrum_span_hz: sr, noise_db,
                psd_db: psd_db.clone(), psd_span_hz, ..Default::default()
            };
        }
        let mean = audio.iter().sum::<f32>() / audio.len() as f32;
        for v in audio.iter_mut() {
            *v -= mean;
        }
        if self.mode == "wfm" {
            let alpha = 1.0 - (-1.0 / (OUT_SR * DEEMPH_TAU)).exp();
            let mut s = self.deemph;
            for v in audio.iter_mut() {
                s += alpha * (*v as f64 - s);
                let y = (s * 0.9).clamp(-1.0, 1.0);
                *v = y as f32;
            }
            self.deemph = s;
        } else {
            for v in audio.iter_mut() {
                *v = (*v * 1.5).clamp(-1.0, 1.0);
            }
        }
        let mut pcm = Vec::with_capacity(audio.len() * 2);
        for v in &audio {
            pcm.extend_from_slice(&((*v * 32767.0) as i16).to_le_bytes());
        }
        AudioChunk {
            pcm,
            rssi,
            ts,
            spectrum: if spectrum.is_empty() { None } else { Some(spectrum) },
            spectrum_bins: 0,
            spectrum_span_hz: sr,
            noise_db,
            psd_db,
            psd_span_hz,
            ..Default::default()
        }
    }

    fn discriminator_pcm(&self, iq: &[Complex32], work_rate: f64) -> Vec<u8> {
        let n = iq.len();
        if n < 2 {
            return Vec::new();
        }
        let mut inst: Vec<f64> = Vec::with_capacity(n - 1);
        for i in 0..n - 1 {
            let d = iq[i + 1] * iq[i].conj();
            inst.push((d.im as f64).atan2(d.re as f64));
        }
        let src_n = inst.len();
        let n16 = ((n as f64 * 16000.0 / work_rate).round() as usize).max(1);
        let mut freqs = Vec::with_capacity(n16);
        let scale = work_rate / (2.0 * PI) * 1.5;
        for i in 0..n16 {
            let pos = (i as f64 * (src_n as f64 / n16 as f64)).min((src_n - 1) as f64);
            let lo = pos.floor() as usize;
            let hi = (lo + 1).min(src_n - 1);
            let frac = pos - lo as f64;
            let v = inst[lo] * (1.0 - frac) + inst[hi] * frac;
            freqs.push(v * scale);
        }
        let n48 = n16 * 3;
        let mut out = Vec::with_capacity(n48 * 2);
        for i in 0..n48 {
            let pos = i as f64 / 3.0;
            let lo = pos.floor() as usize;
            let hi = (lo + 1).min(n16 - 1);
            let frac = pos - lo as f64;
            let v = (freqs[lo] * (1.0 - frac) + freqs[hi] * frac).clamp(-32767.0, 32767.0);
            out.extend_from_slice(&(v as i16).to_le_bytes());
        }
        out
    }
}

impl Dsp {
    pub(crate) fn mock_new(sample_rate: u32) -> Self {
        let mut dsp = Self::new(sample_rate);
        dsp.emit_psd_db = true;
        dsp
    }
    pub(crate) fn mock_set_compute_mode(&mut self, mode: &str) {
        let value = {
            let m = mode.trim().to_lowercase();
            if m == "spectrum" || m == "skip" { m } else { "full".to_string() }
        };
        self.emit_psd_db = true;
        if self.compute_mode == value {
            return;
        }
        self.compute_mode = value.clone();
        if value == "full" {
            self.reset_tails();
        }
    }
    pub(crate) fn mock_set_sample_rate(&mut self, hz: u32) {
        self.sample_rate = hz;
        self.reset_tails();
        self.reset_filters();
        self.fast_key = None;
        self.fast_stages.clear();
    }
    pub(crate) fn mock_reset(&mut self) {
        self.freq = 0;
        self.offset_hz = 0;
        self.mix_phase = 0.0;
        self.reset_tails();
        self.reset_filters();
        self.fast_key = None;
        self.fast_stages.clear();
    }
    pub(crate) fn mock_prepare_tune(&mut self, freq: u64, mode: &str) -> bool {
        if self.mode != mode {
            self.deemph = 0.0;
            self.base_tail.clear();
            self.fused_tail.clear();
            self.fused_pos = 0;
            self.mode = mode.to_string();
        }
        let changed = freq != self.freq || self.freq == 0;
        if !changed && self.offset_hz == 0 {
            return false;
        }
        self.freq = freq;
        self.offset_hz = 0;
        self.mix_phase = 0.0;
        self.iq_tail.clear();
        self.decim_tail.clear();
        self.fused_tail.clear();
        self.fused_pos = 0;
        self.base_tail.clear();
        if changed {
            self.reset_filters();
        }
        changed
    }
    pub(crate) fn mock_demod_iq(&mut self, iq: &[Complex32]) -> AudioChunk {
        self.emit_psd_db = true;
        let mut chunk = self.demod_iq(iq, true, true);
        if chunk.spectrum.is_some() {
            chunk.spectrum_bins = self.bins;
        }
        chunk
    }
    pub(crate) fn mock_set_spectrum_bins(&mut self, bins: usize) {
        if (128..=4096).contains(&bins) && bins.is_power_of_two() && bins != self.bins {
            self.bins = bins;
            self.reset_filters();
        }
    }
    pub(crate) fn mock_set_waterfall_config(&mut self, avg: Option<u32>, flatten: Option<bool>) {
        if let Some(a) = avg {
            let v = a.clamp(1, 12);
            if v != self.wf_avg {
                self.wf_avg = v;
            }
        }
        if let Some(f) = flatten {
            self.wf_flatten = f;
        }
    }
    pub(crate) fn mock_set_spectrum_fps(&mut self, fps: &str) {
        let text = fps.trim().to_lowercase();
        if text.is_empty() || text == "auto" || text == "0" || text == "none" || text == "off" {
            self.spectrum_min_interval = 0.0;
        } else if let Ok(v) = text.parse::<f64>() {
            if v > 0.0 {
                self.spectrum_min_interval = (1.0 / v - 0.006).max(0.010);
            }
        }
    }
    pub(crate) fn mock_set_channel_filter(&mut self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        let mut changed = false;
        if let Some(w) = window {
            let nw = crate::config::normalize_filter_window(w);
            if nw != self.filter_window {
                self.filter_window = nw;
                changed = true;
            }
        }
        if let Some(o) = order {
            let no = crate::config::normalize_filter_order(Some(&serde_json::json!(o)));
            if no != self.filter_order {
                self.filter_order = no;
                changed = true;
            }
        }
        if let Some(a) = audio {
            if a != self.filter_audio {
                self.filter_audio = a;
                changed = true;
            }
        }
        if changed {
            self.filter_cache.clear();
            self.audio_cache.clear();
            self.iq_tail.clear();
            self.audio_tail.clear();
            self.base_tail.clear();
            self.fused_tail.clear();
            self.fused_pos = 0;
        }
    }
    pub(crate) fn mock_set_bandwidth(&mut self, hz: Option<u32>) {
        match hz {
            None => {
                self.bandwidth = None;
                self.iq_tail.clear();
            }
            Some(v) if (500..=250_000).contains(&v) => {
                self.bandwidth = Some(v);
                self.iq_tail.clear();
            }
            _ => {}
        }
    }
    pub(crate) fn mock_set_offset(&mut self, hz: i64) -> bool {
        let sr = self.sample_rate as f64;
        if hz.abs() as f64 > sr * 0.47 {
            return false;
        }
        self.offset_hz = hz;
        self.mix_phase = 0.0;
        true
    }
}

pub struct RtltcpDevice {
    host: String,
    port: u16,
    info: Mutex<SdrInfo>,
    gain_tenths: Mutex<Option<i32>>,
    ppm: Mutex<i32>,
    bias_tee: AtomicBool,
    offset_tuning: AtomicBool,
    direct_sampling: Mutex<i32>,
    digital_agc: AtomicBool,
    dsp: Arc<Mutex<Dsp>>,
    conn: tokio::sync::Mutex<Option<Conn>>,
    last_error: Mutex<String>,
    block_bytes: Mutex<usize>,
    sr_atomic: AtomicU64,
    restart_source: Mutex<Option<std::sync::Arc<dyn Fn() + Send + Sync>>>,
}

fn block_bytes(sr: u32) -> usize {
    ((sr as f64 * 0.068).round() as usize * 2).max(32_768)
}

impl RtltcpDevice {
    pub fn new(host: &str, port: u16, dev_id: &str, sample_rate: u32, gain_tenths: Option<i32>, ppm: i32) -> Self {
        let sr = sample_rate.max(240_000);
        let info = SdrInfo {
            id: dev_id.into(),
            name: format!("RTL-SDR @ {host}:{port}"),
            driver: "rtltcp".into(),
            min_freq: 24_000_000,
            max_freq: 1_766_000_000,
            sample_rate: sr as u64,
            connected: false,
            tuner: String::new(),
            max_sample_rate: MAX_SAMPLE_RATE as u64,
            gain_db: gain_tenths.map(|g| (g as f64 / 10.0 * 10.0).round() / 10.0),
        };
        Self {
            host: host.into(),
            port,
            info: Mutex::new(info),
            gain_tenths: Mutex::new(gain_tenths),
            ppm: Mutex::new(ppm),
            bias_tee: AtomicBool::new(false),
            offset_tuning: AtomicBool::new(false),
            direct_sampling: Mutex::new(0),
            digital_agc: AtomicBool::new(false),
            dsp: Arc::new(Mutex::new(Dsp::new(sr))),
            conn: tokio::sync::Mutex::new(None),
            last_error: Mutex::new(String::new()),
            block_bytes: Mutex::new(block_bytes(sr)),
            sr_atomic: AtomicU64::new(sr as u64),
            restart_source: Mutex::new(None),
        }
    }

    /// Port of `RtltcpDevice.set_compute_mode`: "full" (audio + spectrum),
    /// "spectrum" (spectrum/PSD only) or "skip" (no DSP at all).
    pub fn set_compute_mode(&self, mode: &str) {
        let value = {
            let m = mode.trim().to_lowercase();
            if m == "spectrum" || m == "skip" { m } else { "full".to_string() }
        };
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        // MultiDevice needs the unflattened raw PSD for panorama stitching;
        // enabling it here keeps single-device rtl_tcp chunks unchanged.
        dsp.emit_psd_db = true;
        if dsp.compute_mode == value {
            return;
        }
        dsp.compute_mode = value.clone();
        if value == "full" {
            dsp.reset_tails();
        }
    }

    /// Callback invoked by `notify_failure()` (automatic discovery restarts
    /// a stuck local rtl_tcp helper through it).
    pub fn set_restart_source<F: Fn() + Send + Sync + 'static>(&self, callback: F) {
        *self.restart_source.lock().unwrap_or_else(|e| e.into_inner()) = Some(std::sync::Arc::new(callback));
    }

    pub fn endpoint(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }

    async fn send_option_cmd(&self, cmd: u8, param: u32) -> bool {
        let mut conn = self.conn.lock().await;
        if let Some(c) = conn.as_mut() {
            if let Err(e) = write_cmd(&mut c.stream, cmd, param).await {
                *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = e;
                return false;
            }
        }
        true
    }

    async fn send_cmd(cmd: u8, param: u32) -> Result<(), String> {
        let _ = (cmd, param);
        Ok(())
    }
}

async fn write_cmd(stream: &mut TcpStream, cmd: u8, param: u32) -> Result<(), String> {
    let mut buf = [0u8; 5];
    buf[0] = cmd;
    buf[1..5].copy_from_slice(&param.to_be_bytes());
    stream.write_all(&buf).await.map_err(|e| e.to_string())?;
    stream.flush().await.map_err(|e| e.to_string())
}

#[async_trait]
impl SdrDevice for RtltcpDevice {
    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap().clone()
    }
    fn sample_rate(&self) -> u32 {
        self.sr_atomic.load(Ordering::Relaxed) as u32
    }
    fn last_error(&self) -> String {
        self.last_error.lock().unwrap().clone()
    }
    fn set_compute_mode(&self, mode: &str) {
        RtltcpDevice::set_compute_mode(self, mode);
    }
    fn notify_failure(&self) {
        let cb = self.restart_source.lock().unwrap_or_else(|e| e.into_inner()).clone();
        if let Some(cb) = cb {
            cb();
        }
    }
    fn rtl_endpoint(&self) -> Option<String> {
        Some(self.endpoint())
    }

    async fn open(&self) -> Result<(), String> {
        let res: Result<(), String> = async {
            let addr = format!("{}:{}", self.host, self.port);
            let mut stream = tokio::time::timeout(Duration::from_secs(3), TcpStream::connect(&addr))
                .await
                .map_err(|_| "rtl_tcp connect timeout".to_string())?
                .map_err(|e| e.to_string())?;
            let mut header = [0u8; 12];
            tokio::time::timeout(Duration::from_millis(1500), stream.read_exact(&mut header))
                .await
                .map_err(|_| "rtl_tcp header timeout".to_string())?
                .map_err(|e| e.to_string())?;
            if &header[0..4] != b"RTL0" {
                return Err("not an rtl_tcp server".into());
            }
            let tuner_id = u32::from_be_bytes([header[4], header[5], header[6], header[7]]);
            let (tuner, max_rate): (&str, u32) = match tuner_id {
                1 => ("E4000", 2_400_000),
                2 => ("FC0012", 1_200_000),
                3 => ("FC0013", 1_200_000),
                4 => ("FC2580", 1_200_000),
                5 => ("R820T", 3_200_000),
                6 => ("R828D", 3_200_000),
                _ => ("", 1_200_000),
            };
            let sr = self.sample_rate();
            write_cmd(&mut stream, CMD_SET_SAMPLE_RATE, sr).await?;
            let gain = *self.gain_tenths.lock().unwrap();
            match gain {
                Some(g) => {
                    write_cmd(&mut stream, CMD_SET_GAIN_MODE, 1).await?;
                    write_cmd(&mut stream, CMD_SET_GAIN, g as u32).await?;
                }
                None => write_cmd(&mut stream, CMD_SET_GAIN_MODE, 0).await?,
            }
            let ppm = *self.ppm.lock().unwrap_or_else(|e| e.into_inner());
            let bias_tee = self.bias_tee.load(Ordering::SeqCst);
            let offset_tuning = self.offset_tuning.load(Ordering::SeqCst);
            let direct_sampling = *self
                .direct_sampling
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let digital_agc = self.digital_agc.load(Ordering::SeqCst);
            write_cmd(&mut stream, CMD_SET_PPM, ppm as u32).await?;
            write_cmd(&mut stream, CMD_SET_BIAS_TEE, bias_tee as u32).await?;
            write_cmd(&mut stream, CMD_SET_OFFSET_TUNING, offset_tuning as u32).await?;
            write_cmd(&mut stream, CMD_SET_DIRECT_SAMPLING, direct_sampling as u32).await?;
            write_cmd(&mut stream, CMD_SET_AGC_MODE, digital_agc as u32).await?;
            tokio::time::sleep(Duration::from_millis(50)).await;
            {
                let mut info = self.info.lock().unwrap();
                info.tuner = tuner.into();
                info.max_sample_rate = (MAX_SAMPLE_RATE.min(sr.max(max_rate))) as u64;
                info.connected = true;
            }
            *self.conn.lock().await = Some(Conn { stream });
            Ok(())
        }
        .await;
        if let Err(e) = res {
            *self.last_error.lock().unwrap() = e.clone();
            return Err(e);
        }
        self.last_error.lock().unwrap().clear();
        Ok(())
    }

    async fn close(&self) -> Result<(), String> {
        {
            let mut conn = self.conn.lock().await;
            *conn = None;
        }
        {
            let mut dsp = self.dsp.lock().unwrap();
            dsp.freq = 0;
            dsp.offset_hz = 0;
            dsp.reset_tails();
            dsp.reset_filters();
        }
        self.info.lock().unwrap().connected = false;
        Ok(())
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let changed = {
            let mut dsp = self.dsp.lock().unwrap();
            if dsp.mode != mode {
                dsp.deemph = 0.0;
                dsp.base_tail.clear();
                dsp.fused_tail.clear();
                dsp.fused_pos = 0;
                dsp.mode = mode.to_string();
            }
            let changed = freq != dsp.freq || dsp.freq == 0;
            if !changed && dsp.offset_hz == 0 {
                return Ok(());
            }
            dsp.freq = freq;
            dsp.offset_hz = 0;
            dsp.mix_phase = 0.0;
            dsp.iq_tail.clear();
            dsp.decim_tail.clear();
            dsp.fused_tail.clear();
            dsp.fused_pos = 0;
            dsp.base_tail.clear();
            if changed {
                dsp.reset_filters();
            }
            changed
        };
        if changed {
            let mut conn = self.conn.lock().await;
            if let Some(c) = conn.as_mut() {
                write_cmd(&mut c.stream, CMD_SET_FREQ, freq as u32).await?;
            }
        }
        Ok(())
    }

    fn set_spectrum_bins(&self, bins: usize) {
        let mut dsp = self.dsp.lock().unwrap();
        if (128..=4096).contains(&bins) && bins.is_power_of_two() && bins != dsp.bins {
            dsp.bins = bins;
            dsp.reset_filters();
        }
    }
    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        let mut dsp = self.dsp.lock().unwrap();
        if let Some(a) = avg {
            let v = a.clamp(1, 12);
            if v != dsp.wf_avg {
                dsp.wf_avg = v;
            }
        }
        if let Some(f) = flatten {
            dsp.wf_flatten = f;
        }
    }
    fn set_spectrum_fps(&self, fps: &str) {
        let mut dsp = self.dsp.lock().unwrap();
        let text = fps.trim().to_lowercase();
        if text.is_empty() || text == "auto" || text == "0" || text == "none" || text == "off" {
            dsp.spectrum_min_interval = 0.0;
        } else if let Ok(v) = text.parse::<f64>() {
            if v > 0.0 {
                dsp.spectrum_min_interval = (1.0 / v - 0.006).max(0.010);
            }
        }
    }
    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        let mut dsp = self.dsp.lock().unwrap();
        let mut changed = false;
        if let Some(w) = window {
            let nw = crate::config::normalize_filter_window(w);
            if nw != dsp.filter_window {
                dsp.filter_window = nw;
                changed = true;
            }
        }
        if let Some(o) = order {
            let no = crate::config::normalize_filter_order(Some(&serde_json::json!(o)));
            if no != dsp.filter_order {
                dsp.filter_order = no;
                changed = true;
            }
        }
        if let Some(a) = audio {
            if a != dsp.filter_audio {
                dsp.filter_audio = a;
                changed = true;
            }
        }
        if changed {
            dsp.filter_cache.clear();
            dsp.audio_cache.clear();
            dsp.iq_tail.clear();
            dsp.audio_tail.clear();
            dsp.base_tail.clear();
            dsp.fused_tail.clear();
            dsp.fused_pos = 0;
        }
    }
    fn set_bandwidth(&self, hz: Option<u32>) {
        let mut dsp = self.dsp.lock().unwrap();
        match hz {
            None => {
                dsp.bandwidth = None;
                dsp.iq_tail.clear();
            }
            Some(v) if (500..=250_000).contains(&v) => {
                dsp.bandwidth = Some(v);
                dsp.iq_tail.clear();
            }
            _ => {}
        }
    }
    fn set_offset(&self, hz: i64) -> bool {
        let mut dsp = self.dsp.lock().unwrap();
        let sr = dsp.sample_rate as f64;
        if hz.abs() as f64 > sr * 0.47 {
            return false;
        }
        dsp.offset_hz = hz;
        dsp.mix_phase = 0.0;
        true
    }
    async fn set_gain(&self, db: Option<f64>) -> bool {
        let tenths = db.map(|v| (v * 10.0).round() as i32);
        let res = async {
            let mut conn = self.conn.lock().await;
            let c = conn.as_mut().ok_or_else(|| "device is not open".to_string())?;
            match tenths {
                Some(t) => {
                    write_cmd(&mut c.stream, CMD_SET_GAIN_MODE, 1).await?;
                    write_cmd(&mut c.stream, CMD_SET_GAIN, t as u32).await?;
                }
                None => write_cmd(&mut c.stream, CMD_SET_GAIN_MODE, 0).await?,
            }
            Ok::<(), String>(())
        }
        .await;
        if res.is_err() {
            return false;
        }
        *self.gain_tenths.lock().unwrap() = tenths;
        self.info.lock().unwrap().gain_db = tenths.map(|t| (t as f64 / 10.0 * 10.0).round() / 10.0);
        true
    }
    fn hardware_options(&self) -> Option<Value> {
        Some(json!({
            "ppm": *self.ppm.lock().unwrap_or_else(|e| e.into_inner()),
            "ppm_supported": true,
            "bias_tee": self.bias_tee.load(Ordering::SeqCst),
            "bias_tee_supported": true,
            "offset_tuning": self.offset_tuning.load(Ordering::SeqCst),
            "offset_tuning_supported": true,
            "direct_sampling": *self.direct_sampling.lock().unwrap_or_else(|e| e.into_inner()),
            "direct_sampling_supported": true,
            "digital_agc": self.digital_agc.load(Ordering::SeqCst),
            "digital_agc_supported": true,
        }))
    }
    async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
        let name = key.trim().to_ascii_lowercase();
        match name.as_str() {
            "ppm" => {
                let Some(parsed) = parse_option_i64(value, -1000, 1000) else {
                    return false;
                };
                let param = parsed as i32 as u32;
                if !self.send_option_cmd(CMD_SET_PPM, param).await {
                    return false;
                }
                *self.ppm.lock().unwrap_or_else(|e| e.into_inner()) = parsed as i32;
            }
            "bias_tee" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                if !self.send_option_cmd(CMD_SET_BIAS_TEE, parsed as u32).await {
                    return false;
                }
                self.bias_tee.store(parsed, Ordering::SeqCst);
            }
            "offset_tuning" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                if !self.send_option_cmd(CMD_SET_OFFSET_TUNING, parsed as u32).await {
                    return false;
                }
                self.offset_tuning.store(parsed, Ordering::SeqCst);
            }
            "digital_agc" => {
                let Some(parsed) = parse_option_bool(value) else {
                    return false;
                };
                if !self.send_option_cmd(CMD_SET_AGC_MODE, parsed as u32).await {
                    return false;
                }
                self.digital_agc.store(parsed, Ordering::SeqCst);
            }
            "direct_sampling" => {
                let Some(parsed) = parse_option_i64(value, 0, 2) else {
                    return false;
                };
                if !self.send_option_cmd(CMD_SET_DIRECT_SAMPLING, parsed as u32).await {
                    return false;
                }
                *self.direct_sampling.lock().unwrap_or_else(|e| e.into_inner()) = parsed as i32;
            }
            _ => return false,
        }
        true
    }
    async fn set_sample_rate(&self, hz: u32) -> bool {
        if !(240_000..=3_200_000).contains(&hz) {
            return false;
        }
        let res = async {
            let mut conn = self.conn.lock().await;
            let c = conn.as_mut().ok_or_else(|| "device is not open".to_string())?;
            write_cmd(&mut c.stream, CMD_SET_SAMPLE_RATE, hz).await?;
            Ok::<(), String>(())
        }
        .await;
        if res.is_err() {
            return false;
        }
        {
            let mut dsp = self.dsp.lock().unwrap();
            dsp.sample_rate = hz;
            dsp.reset_tails();
            dsp.reset_filters();
            dsp.fast_key = None;
            dsp.fast_stages.clear();
        }
        self.sr_atomic.store(hz as u64, Ordering::Relaxed);
        *self.block_bytes.lock().unwrap() = block_bytes(hz);
        self.info.lock().unwrap().sample_rate = hz as u64;
        true
    }
    async fn skip(&self) -> Result<(), String> {
        let block = *self.block_bytes.lock().unwrap();
        let mut conn = self.conn.lock().await;
        let c = conn.as_mut().ok_or_else(|| "device is not open".to_string())?;
        let mut buf = vec![0u8; block];
        tokio::time::timeout(Duration::from_millis(500), c.stream.read_exact(&mut buf))
            .await
            .map_err(|_| "rtl_tcp stream timeout".to_string())?
            .map_err(|e| e.to_string())?;
        Ok(())
    }
    async fn drain(&self) -> Result<usize, String> {
        // Drain whatever is already pending on the socket, bounded by 80 ms total.
        let deadline = Instant::now() + Duration::from_millis(80);
        let mut total = 0usize;
        loop {
            if Instant::now() >= deadline {
                break;
            }
            let mut conn = self.conn.lock().await;
            let c = conn.as_mut().ok_or_else(|| "device is not open".to_string())?;
            let mut buf = [0u8; 8192];
            match tokio::time::timeout(Duration::from_millis(15), c.stream.read(&mut buf)).await {
                Ok(Ok(0)) => break,
                Ok(Ok(n)) => total += n,
                Ok(Err(e)) => return Err(e.to_string()),
                Err(_) => break,
            }
        }
        Ok(total)
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        let block = *self.block_bytes.lock().unwrap();
        let mut raw = vec![0u8; block];
        {
            let mut conn = self.conn.lock().await;
            let c = conn.as_mut().ok_or_else(|| "device is not open".to_string())?;
            tokio::time::timeout(Duration::from_secs(1), c.stream.read_exact(&mut raw))
                .await
                .map_err(|_| "rtl_tcp stream timeout".to_string())?
                .map_err(|e| e.to_string())?;
        }
        let dsp = self.dsp.clone();
        let raw_for_chunk = raw.clone();
        let mut chunk = tokio::task::spawn_blocking(move || {
            let mut guard = dsp.lock().unwrap();
            guard.demod(&raw)
        })
        .await
        .map_err(|e| e.to_string())?;
        let bins = self.dsp.lock().unwrap().bins;
        if chunk.spectrum.is_some() {
            chunk.spectrum_bins = bins;
        }
        chunk.iq_cu8 = Some(raw_for_chunk);
        Ok(chunk)
    }
}

// ---------------------------------------------------------------------------
// Ettus/NI USRP B200mini backend via the sdrscan-uhd shared library
// ---------------------------------------------------------------------------
fn b200_max_rate() -> u32 {
    // Default to the full B200mini range.  On weak USB 3.0 links UHD can
    // overflow above ~20 MS/s sc16; SDRSCAN_B200_MAX_RATE can cap the rate.
    let fallback = 56_000_000u32;
    std::env::var("SDRSCAN_B200_MAX_RATE")
        .ok()
        .and_then(|v| v.trim().parse::<u32>().ok())
        .unwrap_or(fallback)
        .clamp(1_000_000, 56_000_000)
}

const B200_FILTER_MIN: i64 = 200_000;
const B200_FILTER_MAX: i64 = 56_000_000;
const B200_FILTER_CHOICES: [u32; 14] = [
    200_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000,
    10_000_000, 16_000_000, 20_000_000, 25_000_000, 32_000_000,
    40_000_000, 50_000_000, 56_000_000,
];
const B200_WIRE_FORMATS: [&str; 3] = ["sc16", "sc12", "sc8"];
const B200_NUM_RECV_FRAMES_OPTIONS: [u32; 7] = [16, 32, 64, 128, 256, 512, 1024];
const B200_DEFAULT_WIRE_FORMAT: &str = "sc12";
// The Windows shared library enables WinUSB RAW_IO and rounds transfers to
// a 1024-byte boundary.  12280 -> 12288 B is the largest raw transfer that
// works reliably on B200mini here; 64 queued frames sustain 50 MS/s sc12.
#[cfg(windows)]
const B200_RECV_FRAME_SIZE_OPTIONS: [u32; 2] = [8176, 12280];
#[cfg(not(windows))]
const B200_RECV_FRAME_SIZE_OPTIONS: [u32; 3] = [8176, 16360, 16384];
#[cfg(windows)]
const B200_MAX_RECV_FRAME_SIZE: u32 = 12280;
#[cfg(not(windows))]
const B200_MAX_RECV_FRAME_SIZE: u32 = 32768;
// Linux and macOS default to larger rings; high-rate stability on our stack
// has not been verified on real hardware yet.
#[cfg(windows)]
const B200_DEFAULT_NUM_RECV_FRAMES: u32 = 64;
#[cfg(not(windows))]
const B200_DEFAULT_NUM_RECV_FRAMES: u32 = 256;
#[cfg(windows)]
const B200_DEFAULT_RECV_FRAME_SIZE: u32 = 12280;
#[cfg(not(windows))]
const B200_DEFAULT_RECV_FRAME_SIZE: u32 = 16384;
const B200_CLOCK_SOURCES: [&str; 2] = ["internal", "external"];
const B200_TIME_SOURCES: [&str; 2] = ["internal", "external"];
const B200_MASTER_CLOCK_MIN: u32 = 5_000_000;
const B200_MASTER_CLOCK_MAX: u32 = 56_000_000;
const B200_MASTER_CLOCK_CHOICES: [u32; 8] = [
    5_000_000, 10_000_000, 16_000_000, 20_000_000,
    32_000_000, 40_000_000, 50_000_000, 56_000_000,
];

/// Split managed UHD args (USB wire format / buffers / clock) from extra args.
fn parse_b200_args(args: &str) -> (String, Option<u32>, Option<u32>, Option<u32>, String, String, String) {
    let mut wire = B200_DEFAULT_WIRE_FORMAT.to_string();
    let mut frames: Option<u32> = Some(B200_DEFAULT_NUM_RECV_FRAMES);
    let mut frame_size: Option<u32> = Some(B200_DEFAULT_RECV_FRAME_SIZE);
    let mut master_clock: Option<u32> = None;
    let mut clock_source = "internal".to_string();
    let mut time_source = "internal".to_string();
    let mut extra: Vec<String> = Vec::new();
    for raw in args.replace(';', ",").split(',') {
        let token = raw.trim();
        if token.is_empty() {
            continue;
        }
        let (key, value) = match token.split_once('=') {
            Some((k, v)) => (k.trim().to_ascii_lowercase(), v.trim()),
            None => (token.to_ascii_lowercase(), ""),
        };
        match key.as_str() {
            "otw_format" => {
                let low = value.to_ascii_lowercase();
                if B200_WIRE_FORMATS.contains(&low.as_str()) {
                    wire = low;
                }
            }
            "num_recv_frames" => {
                if let Ok(v) = value.parse::<f64>() {
                    let n = v.round() as i64;
                    if (1..=4096).contains(&n) {
                        frames = Some(n as u32);
                    }
                }
            }
            "recv_frame_size" => {
                if let Ok(v) = value.parse::<f64>() {
                    let n = v.round() as i64;
                    if (512..=32768).contains(&n) {
                        frame_size = Some((n as u32).min(B200_MAX_RECV_FRAME_SIZE));
                    }
                }
            }
            "master_clock_rate" => {
                if let Ok(v) = value.parse::<f64>() {
                    if v.is_finite() {
                        let n = v.round() as i64;
                        if (B200_MASTER_CLOCK_MIN as i64..=B200_MASTER_CLOCK_MAX as i64).contains(&n) {
                            master_clock = Some(n as u32);
                        }
                    }
                }
            }
            "clock_source" => {
                let low = value.to_ascii_lowercase();
                if B200_CLOCK_SOURCES.contains(&low.as_str()) {
                    clock_source = low;
                }
            }
            "time_source" => {
                let low = value.to_ascii_lowercase();
                if B200_TIME_SOURCES.contains(&low.as_str()) {
                    time_source = low;
                }
            }
            _ => extra.push(token.to_string()),
        }
    }
    (wire, frames, frame_size, master_clock, clock_source, time_source, extra.join(","))
}

pub struct B200DeviceInfo {
    pub serial: String,
    pub product: String,
    pub name: String,
    pub index: usize,
}

static B200_LIB_MISSING_LOGGED: AtomicBool = AtomicBool::new(false);
/// libuhd's device enumeration is not safe while a device session is active in
/// the same process (it re-opens WinUSB and crashes).  While at least one
/// in-process B200 session is open, discovery serves the cached scan result.
static NATIVE_UHD_SESSIONS: AtomicUsize = AtomicUsize::new(0);
static NATIVE_UHD_LIST_LOCK: Mutex<()> = Mutex::new(());
static LAST_B200_LIST: Mutex<String> = Mutex::new(String::new());

fn parse_kv(text: &str) -> HashMap<String, String> {
    let mut out = HashMap::new();
    for token in text.split_whitespace() {
        if let Some((key, value)) = token.split_once('=') {
            out.insert(key.trim().to_ascii_lowercase(), value.trim().to_string());
        }
    }
    out
}

struct B200Conn {
    backend: B200Backend,
}

enum B200Backend {
    Bridge {
        ctrl: TcpStream,
        ctrl_buf: Vec<u8>,
    },
    Native {
        api: UhdNativeApi,
        handle: usize,
        stop: Arc<AtomicBool>,
        thread: Option<std::thread::JoinHandle<()>>,
        _lib: Arc<UhdNativeLib>,
    },
}

async fn b200_read_reply(
    ctrl: &mut TcpStream,
    buf: &mut Vec<u8>,
    timeout_ms: u64,
) -> Result<String, String> {
    let wait = Duration::from_millis(timeout_ms);
    loop {
        if let Some(pos) = buf.iter().position(|&b| b == b'\n') {
            let mut line: Vec<u8> = buf.drain(..=pos).collect();
            if line.last() == Some(&b'\n') {
                line.pop();
            }
            if line.last() == Some(&b'\r') {
                line.pop();
            }
            let text = String::from_utf8_lossy(&line).trim().to_string();
            if let Some(rest) = text.strip_prefix("OK") {
                return Ok(rest.trim().to_string());
            }
            if let Some(rest) = text.strip_prefix("ERR") {
                return Err(format!("UHD bridge: {}", rest.trim()));
            }
            return Err(format!("UHD bridge returned unexpected reply: {text}"));
        }
        let mut tmp = [0u8; 512];
        let n = tokio::time::timeout(wait, ctrl.read(&mut tmp))
            .await
            .map_err(|_| "UHD bridge reply timeout".to_string())?
            .map_err(|e| e.to_string())?;
        if n == 0 {
            return Err("UHD bridge closed control channel".to_string());
        }
        buf.extend_from_slice(&tmp[..n]);
    }
}

#[derive(Clone, Copy)]
struct UhdNativeApi {
    control: unsafe extern "C" fn(*mut c_void, *const c_char, *mut c_char, c_int) -> c_int,
    recv: unsafe extern "C" fn(*mut c_void, *mut c_void, usize, *mut u32, c_int) -> c_long,
    close: unsafe extern "C" fn(*mut c_void),
    abandon: Option<unsafe extern "C" fn(*mut c_void)>,
}

struct UhdNativeLib {
    _lib: libloading::Library,
    _preloads: Vec<libloading::Library>,
    abandoned_count: Option<UhdAbandonedCountFn>,
    reset_fx3: Option<UhdResetFx3Fn>,
    api: UhdNativeApi,
    open: unsafe extern "C" fn(
        *const c_char,
        *const c_char,
        f64,
        f64,
        f64,
        *const c_char,
        f64,
        *mut c_char,
        c_int,
    ) -> *mut c_void,
    list: unsafe extern "C" fn(*mut c_char, c_int) -> c_int,
}

type UhdOpenFn = unsafe extern "C" fn(
    *const c_char,
    *const c_char,
    f64,
    f64,
    f64,
    *const c_char,
    f64,
    *mut c_char,
    c_int,
) -> *mut c_void;
type UhdControlFn =
    unsafe extern "C" fn(*mut c_void, *const c_char, *mut c_char, c_int) -> c_int;
type UhdRecvFn =
    unsafe extern "C" fn(*mut c_void, *mut c_void, usize, *mut u32, c_int) -> c_long;
type UhdCloseFn = unsafe extern "C" fn(*mut c_void);
type UhdAbandonFn = unsafe extern "C" fn(*mut c_void);
type UhdAbandonedCountFn = unsafe extern "C" fn() -> u64;
type UhdResetFx3Fn = unsafe extern "C" fn(*const c_char, *mut c_char, c_int) -> c_int;
type UhdListFn = unsafe extern "C" fn(*mut c_char, c_int) -> c_int;

impl UhdNativeLib {
    fn abandoned_sessions(&self) -> u64 {
        match self.abandoned_count {
            Some(count) => unsafe { count() },
            None => 0,
        }
    }
}

unsafe fn load_uhd_symbols(
    lib: libloading::Library,
    preloads: Vec<libloading::Library>,
) -> Result<UhdNativeLib, String> {
    let open = *lib
        .get::<UhdOpenFn>(b"sdrscan_uhd_open\0")
        .map_err(|e| format!("sdrscan_uhd_open: {e}"))?;
    let control = *lib
        .get::<UhdControlFn>(b"sdrscan_uhd_control\0")
        .map_err(|e| format!("sdrscan_uhd_control: {e}"))?;
    let recv = *lib
        .get::<UhdRecvFn>(b"sdrscan_uhd_recv\0")
        .map_err(|e| format!("sdrscan_uhd_recv: {e}"))?;
    let close = *lib
        .get::<UhdCloseFn>(b"sdrscan_uhd_close\0")
        .map_err(|e| format!("sdrscan_uhd_close: {e}"))?;
    let abandon = lib
        .get::<UhdAbandonFn>(b"sdrscan_uhd_abandon\0")
        .ok()
        .map(|s| *s);
    let abandoned_count = lib
        .get::<UhdAbandonedCountFn>(b"sdrscan_uhd_abandoned_count\0")
        .ok()
        .map(|s| *s);
    let reset_fx3 = lib
        .get::<UhdResetFx3Fn>(b"sdrscan_uhd_reset_fx3\0")
        .ok()
        .map(|s| *s);
    let list = *lib
        .get::<UhdListFn>(b"sdrscan_uhd_list\0")
        .map_err(|e| format!("sdrscan_uhd_list: {e}"))?;
    Ok(UhdNativeLib {
        _lib: lib,
        _preloads: preloads,
        abandoned_count,
        reset_fx3,
        api: UhdNativeApi { control, recv, close, abandon },
        open,
        list,
    })
}

fn load_uhd_library(path: &Path) -> Result<UhdNativeLib, String> {
    unsafe {
        let lib = libloading::Library::new(path)
            .map_err(|e| format!("cannot load {}: {e}", path.display()))?;
        load_uhd_symbols(lib, Vec::new())
    }
}

/// Load an isolated per-session copy of the UHD wrapper + UHD runtime on Windows.
///
/// libuhd keeps a process-global libusb session alive as long as any leaked
/// (abandoned after USB loss) UHD object exists.  After a B200 replug that stale
/// session prevents the next `multi_usrp::make` from seeing the re-enumerated
/// device, producing an endless firmware-load loop.  Loading fresh copies of
/// the wrapper and of `uhd.dll` under a unique name gives each session its own
/// UHD globals while still working entirely through the DLL API in-process.
/// Clean copies are pooled and reused across failed reconnect attempts; a copy
/// that had to abandon a UHD session stays loaded forever (and is never
/// reused), because abandoned objects can still reference its code/data.
#[cfg(windows)]
static UHD_CLEAN_POOL: Mutex<Vec<Arc<UhdNativeLib>>> = Mutex::new(Vec::new());
#[cfg(windows)]
static UHD_KEEPALIVE: Mutex<Vec<Arc<UhdNativeLib>>> = Mutex::new(Vec::new());

#[cfg(windows)]
fn load_uhd_library_copy(original_path: &Path) -> Result<Arc<UhdNativeLib>, String> {
    use std::sync::atomic::AtomicUsize;
    static NEXT_GEN: AtomicUsize = AtomicUsize::new(0);
    const TAGS: &[u8] = b"0123456789abcdefghijklmnopqrstuvwxyz";

    let src_dir = original_path
        .parent()
        .ok_or_else(|| "UHD library path has no parent directory".to_string())?;
    let uhd_src = src_dir.join("uhd.dll");
    let usb_src = src_dir.join("libusb-1.0.dll");
    if !uhd_src.is_file() {
        return Err(format!("UHD runtime not found: {}", uhd_src.display()));
    }
    const GEN_LIMIT: usize = 36 * 36 * 36;
    let generation = NEXT_GEN.fetch_add(1, Ordering::SeqCst);
    if generation >= GEN_LIMIT {
        return shared_uhd_library(original_path);
    }
    // Three base-36 characters keep the replacement import name exactly seven
    // characters ("uhd.dll" -> e.g. "0a7.dll") while allowing 46656 copies.
    let uhd_name = format!(
        "{}{}{}.dll",
        TAGS[generation % 36] as char,
        TAGS[(generation / 36) % 36] as char,
        TAGS[(generation / (36 * 36)) % 36] as char
    );
    let gen_dir = std::env::temp_dir()
        .join("sdrscan-uhd-gen")
        .join(format!("{}-{}", std::process::id(), generation));
    let _ = std::fs::remove_dir_all(&gen_dir);
    std::fs::create_dir_all(&gen_dir)
        .map_err(|e| format!("cannot create UHD session dir {}: {e}", gen_dir.display()))?;

    // Patch the wrapper's import table copy ("uhd.dll" -> "0a7.dll", same
    // length) so this wrapper binds to its own fresh UHD runtime.
    let mut wrapper_bytes = std::fs::read(original_path)
        .map_err(|e| format!("cannot read {}: {e}", original_path.display()))?;
    let needle = b"\x00uhd.dll\x00";
    let replacement = format!("\x00{uhd_name}\x00").into_bytes();
    if replacement.len() != needle.len() {
        return Err("UHD wrapper import name length mismatch".to_string());
    }
    let positions: Vec<usize> = wrapper_bytes
        .windows(needle.len())
        .enumerate()
        .filter_map(|(i, w)| (w == needle).then_some(i))
        .collect();
    if positions.len() != 1 {
        return Err(format!(
            "UHD wrapper import table unexpected layout ({})",
            positions.len()
        ));
    }
    let p = positions[0];
    wrapper_bytes[p..p + needle.len()].copy_from_slice(&replacement);
    let wrapper_dst = gen_dir.join("sdrscan-uhd.dll");
    let uhd_dst = gen_dir.join(&uhd_name);
    std::fs::write(&wrapper_dst, &wrapper_bytes)
        .map_err(|e| format!("cannot write {}: {e}", wrapper_dst.display()))?;
    // Copies (not hard links): Windows deduplicates hard links by file
    // identity, which would bind the wrapper to the already-loaded uhd.dll
    // instead of an isolated runtime under the generated module name.
    std::fs::copy(&uhd_src, &uhd_dst)
        .map_err(|e| format!("cannot copy UHD runtime: {e}"))?;
    let usb_dst = gen_dir.join("libusb-1.0.dll");
    let _ = std::fs::copy(&usb_src, &usb_dst);

    unsafe {
        let mut preloads: Vec<libloading::Library> = Vec::new();
        if usb_dst.is_file() {
            let usb = libloading::Library::new(&usb_dst)
                .map_err(|e| format!("cannot preload libusb: {e}"))?;
            preloads.push(usb);
        }
        let uhd = libloading::Library::new(&uhd_dst)
            .map_err(|e| format!("cannot preload {}: {e}", uhd_dst.display()))?;
        preloads.push(uhd);
        let wrapper = libloading::Library::new(&wrapper_dst)
            .map_err(|e| format!("cannot load {}: {e}", wrapper_dst.display()))?;
        let lib = Arc::new(load_uhd_symbols(wrapper, preloads)?);
        Ok(lib)
    }
}

#[cfg(windows)]
fn acquire_uhd_library(original_path: &Path) -> Result<Arc<UhdNativeLib>, String> {
    if let Some(lib) = UHD_CLEAN_POOL
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .pop()
    {
        return Ok(lib);
    }
    load_uhd_library_copy(original_path)
}

#[cfg(windows)]
fn release_uhd_library(lib: Arc<UhdNativeLib>, contaminated: bool) {
    if contaminated {
        // Never unload a contaminated copy: abandoned UHD objects/threads may
        // still reference code/data inside these modules.
        UHD_KEEPALIVE
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .push(lib);
    } else {
        UHD_CLEAN_POOL
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .push(lib);
    }
}

#[cfg(not(windows))]
fn acquire_uhd_library(original_path: &Path) -> Result<Arc<UhdNativeLib>, String> {
    shared_uhd_library(original_path)
}

#[cfg(not(windows))]
fn release_uhd_library(_lib: Arc<UhdNativeLib>, _contaminated: bool) {}

/// Keep the UHD shared library loaded for the whole process lifetime: the
/// WinUSB RAW_IO hook patches uhd.dll's IAT once, and unloading/reloading the
/// library between opens would leave it pointing at unmapped code.
fn shared_uhd_library(path: &Path) -> Result<Arc<UhdNativeLib>, String> {
    static CACHE: Mutex<Option<(PathBuf, Arc<UhdNativeLib>)>> = Mutex::new(None);
    let mut guard = CACHE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some((cached_path, lib)) = guard.as_ref() {
        if cached_path == path {
            return Ok(lib.clone());
        }
    }
    let lib = Arc::new(load_uhd_library(path)?);
    *guard = Some((path.to_path_buf(), lib.clone()));
    Ok(lib)
}

fn uhd_library_names() -> &'static [&'static str] {
    #[cfg(windows)]
    {
        &["sdrscan-uhd.dll"]
    }
    #[cfg(not(windows))]
    {
        &["sdrscan-uhd.so", "libsdrscan-uhd.so"]
    }
}

/// Locate the in-process UHD shared library (sdrscan-uhd.dll/.so).  Returns
/// None when the library is not installed; B200 support is then unavailable.
pub fn find_uhd_library() -> Option<PathBuf> {
    if let Ok(raw) = std::env::var("SDRSCAN_UHD_LIBRARY") {
        let text = raw.trim().trim_matches('"');
        if !text.is_empty() {
            let path = PathBuf::from(text);
            if path.is_file() {
                return Some(path);
            }
        }
    }
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let mut cur = Some(dir);
            for _ in 0..5 {
                if let Some(d) = cur {
                    roots.push(d.to_path_buf());
                    cur = d.parent();
                } else {
                    break;
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        roots.push(cwd.clone());
        roots.push(cwd.join("native").join("uhd-bridge").join("build"));
        roots.push(cwd.join("native").join("uhd-bridge").join("build").join("Release"));
        if let Some(parent) = cwd.parent() {
            roots.push(parent.to_path_buf());
            roots.push(parent.join("vendor").join("windows-uhd"));
        }
    }
    let subs = [
        PathBuf::new(),
        PathBuf::from("bin"),
        PathBuf::from("vendor").join("windows-uhd"),
    ];
    for root in &roots {
        for sub in &subs {
            for name in uhd_library_names() {
                let candidate = root.join(sub).join(name);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    if let Ok(paths) = std::env::var("PATH") {
        for dir in std::env::split_paths(&paths) {
            for name in uhd_library_names() {
                let candidate = dir.join(name);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    None
}

fn big_stack<T: Send + 'static>(
    f: impl FnOnce() -> T + Send + 'static,
) -> Result<T, String> {
    std::thread::Builder::new()
        .name("sdrscan-uhd-call".into())
        .stack_size(16 * 1024 * 1024)
        .spawn(f)
        .map_err(|e| format!("cannot start UHD call thread: {e}"))?
        .join()
        .map_err(|_| "UHD call thread panicked".to_string())
}

fn native_control(api: UhdNativeApi, handle: usize, line: &str) -> Result<String, String> {
    let c_line = CString::new(line).map_err(|_| "invalid UHD control command".to_string())?;
    let mut buf = [0 as c_char; 1024];
    let rc = unsafe {
        (api.control)(
            handle as *mut c_void,
            c_line.as_ptr(),
            buf.as_mut_ptr(),
            buf.len() as c_int,
        )
    };
    let text = unsafe { CStr::from_ptr(buf.as_ptr()) }
        .to_string_lossy()
        .trim()
        .to_string();
    if rc == 0 {
        Ok(text)
    } else {
        Err(format!("UHD: {text}"))
    }
}

fn native_abandon_and_close(api: UhdNativeApi, handle: usize) {
    if let Some(abandon) = api.abandon {
        unsafe { abandon(handle as *mut c_void) };
    }
    unsafe { (api.close)(handle as *mut c_void) };
}

async fn b200_ctrl_request(conn: &mut B200Conn, line: &str) -> Result<String, String> {
    match &mut conn.backend {
        B200Backend::Bridge { ctrl, ctrl_buf } => {
            let payload = format!("{line}\n");
            tokio::time::timeout(Duration::from_secs(3), ctrl.write_all(payload.as_bytes()))
                .await
                .map_err(|_| "UHD bridge command timeout".to_string())?
                .map_err(|e| e.to_string())?;
            let _ = tokio::time::timeout(Duration::from_secs(3), ctrl.flush()).await;
            b200_read_reply(ctrl, ctrl_buf, 3000).await
        }
        B200Backend::Native { api, handle, .. } => {
            let api = *api;
            let handle = *handle;
            let line = line.to_string();
            tokio::task::spawn_blocking(move || {
                match big_stack(move || native_control(api, handle, &line)) {
                    Ok(res) => res,
                    Err(e) => Err(e),
                }
            })
            .await
            .map_err(|e| format!("UHD control task failed: {e}"))?
        }
    }
}

fn parse_b200_list(stdout: &str) -> Vec<B200DeviceInfo> {
    let mut items: Vec<B200DeviceInfo> = Vec::new();
    for line in stdout.lines() {
        if line.trim().is_empty() {
            continue;
        }
        let parts: Vec<&str> = line.split('\t').map(|s| s.trim()).collect();
        if parts.len() < 2 {
            continue;
        }
        let serial = parts[0].to_string();
        let product = parts[1].to_string();
        let name = if parts.len() > 2 && !parts[2].is_empty() {
            parts[2].to_string()
        } else {
            product.clone()
        };
        let index = items.len();
        items.push(B200DeviceInfo { serial, product, name, index });
    }
    items
}

pub async fn list_b200_devices() -> Vec<B200DeviceInfo> {
    if find_uhd_library().is_none() {
        if !B200_LIB_MISSING_LOGGED.swap(true, Ordering::Relaxed) {
            eprintln!("[discovery] UHD shared library not installed; USRP B200 support is unavailable");
        }
        return Vec::new();
    }
    if let Some(lib_path) = find_uhd_library() {
        if NATIVE_UHD_SESSIONS.load(Ordering::SeqCst) > 0 {
            let cached = LAST_B200_LIST
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            return parse_b200_list(&cached);
        }
        if let Ok(lib) = shared_uhd_library(&lib_path) {
            let list_res = tokio::task::spawn_blocking(move || {
                let _guard = NATIVE_UHD_LIST_LOCK
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                let mut buf = vec![0 as c_char; 65536];
                let rc = unsafe { (lib.list)(buf.as_mut_ptr(), buf.len() as c_int) };
                if rc != 0 {
                    return String::new();
                }
                unsafe { CStr::from_ptr(buf.as_ptr()) }
                    .to_string_lossy()
                    .to_string()
            })
            .await;
            if let Ok(text) = list_res {
                *LAST_B200_LIST.lock().unwrap_or_else(|e| e.into_inner()) = text.clone();
                return parse_b200_list(&text);
            }
        }
    }
    Vec::new()
}

/// Software "replug" of running B200 receiver(s) through the UHD DLL: send the
/// FX3 firmware reset request (B200_VREQ_FX3_RESET) so the USB controller
/// reboots into its bootloader and re-enumerates.  UHD then reloads firmware +
/// FPGA instead of reusing the wedged streaming state left by an unclean core
/// stop.  Must run before this process opens any UHD session.
#[cfg(windows)]
pub async fn reset_windows_b200_ports_for_startup() {
    let Some(lib_path) = find_uhd_library() else {
        eprintln!("[usb] UHD library not found; cannot reset B200 FX3");
        return;
    };
    let lib = match shared_uhd_library(&lib_path) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[usb] cannot load UHD library for B200 reset: {e}");
            return;
        }
    };
    let Some(reset) = lib.reset_fx3 else {
        eprintln!("[usb] sdrscan-uhd library has no FX3 reset export; skipping B200 reset");
        return;
    };
    let result = tokio::task::spawn_blocking(move || {
        let mut err = [0 as c_char; 512];
        let n = unsafe { reset(std::ptr::null(), err.as_mut_ptr(), err.len() as c_int) };
        let msg = unsafe { CStr::from_ptr(err.as_ptr()) }
            .to_string_lossy()
            .trim()
            .to_string();
        (n, msg)
    })
    .await;
    match result {
        Ok((n, msg)) if n > 0 => {
            eprintln!("[usb] reset FX3 on {n} B200 device(s); waiting for re-enumeration");
            // FX3 reboot + USB bootloader enumeration takes several seconds;
            // calling UHD too early makes firmware loading fail with
            // "Failed to read EEPROM" and leaves discovery with placeholders.
            tokio::time::sleep(Duration::from_secs(7)).await;
            let expected = n as usize;
            for _ in 0..25 {
                let found = list_b200_devices().await;
                let ready = found
                    .iter()
                    .filter(|d| !d.serial.trim().is_empty())
                    .count();
                if ready >= expected {
                    let serials: Vec<String> = found
                        .iter()
                        .filter(|d| !d.serial.trim().is_empty())
                        .map(|d| d.serial.clone())
                        .collect();
                    eprintln!(
                        "[usb] B200 ready after FX3 reset: {}",
                        serials.join(", ")
                    );
                    return;
                }
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
            eprintln!("[usb] B200 did not enumerate after FX3 reset");
        }
        Ok((_, msg)) if msg.contains("no B200") || msg.contains("not found") => {}
        Ok((_, msg)) => {
            if !msg.is_empty() {
                eprintln!("[usb] B200 FX3 reset failed: {msg}");
            }
        }
        Err(e) => eprintln!("[usb] B200 FX3 reset task failed: {e}"),
    }
}

#[cfg(not(windows))]
pub async fn reset_windows_b200_ports_for_startup() {}

pub struct B200Device {
    info: Mutex<SdrInfo>,
    serial: Mutex<String>,
    antenna: Mutex<String>,
    baseband_filter_hz: Mutex<Option<u32>>,
    wire_format: Mutex<String>,
    num_recv_frames: Mutex<Option<u32>>,
    recv_frame_size: Mutex<Option<u32>>,
    master_clock_rate: Mutex<Option<u32>>,
    clock_source: Mutex<String>,
    time_source: Mutex<String>,
    uhd_args: String,
    gain_db: Mutex<f64>,
    dsp: Arc<Mutex<Dsp>>,
    conn: tokio::sync::Mutex<Option<B200Conn>>,
    frames: tokio::sync::Mutex<Option<tokio::sync::mpsc::Receiver<Result<(Vec<u8>, u32), String>>>>,
    reader: Mutex<Option<tokio::task::JoinHandle<()>>>,
    opened: AtomicBool,
    /// Set after a native UHD read/control failure so close() abandons the
    /// session instead of running libuhd destructors on a dead USB device.
    faulted: AtomicBool,
    wideband_iq: AtomicBool,
    want_iq_cu8: AtomicBool,
    last_error: Mutex<String>,
    sr_atomic: AtomicU64,
    /// Android: external glibc UHD helper (control port; data port = +1).
    bridge: Option<(String, u16)>,
}

impl B200Device {
    pub fn new(serial: &str, sample_rate: u32) -> Self {
        Self::with_options(serial, sample_rate, "b2000", None, "", "")
    }

    pub fn with_bridge(
        host: &str,
        port: u16,
        dev_id: &str,
        sample_rate: u32,
        gain: Option<f64>,
        antenna: &str,
        args: &str,
    ) -> Self {
        let mut dev = Self::with_options("", sample_rate, dev_id, gain, antenna, args);
        dev.bridge = Some((host.to_string(), port));
        dev
    }

    pub fn with_options(
        serial: &str,
        sample_rate: u32,
        dev_id: &str,
        gain: Option<f64>,
        antenna: &str,
        args: &str,
    ) -> Self {
        let max_rate = b200_max_rate();
        let rate = sample_rate.clamp(1_000_000, max_rate);
        let gain_db = gain
            .filter(|v| v.is_finite())
            .unwrap_or(40.0)
            .clamp(0.0, 76.0);
        let info = SdrInfo {
            id: dev_id.to_string(),
            name: "USRP B200mini".to_string(),
            driver: "b200".to_string(),
            min_freq: 70_000_000,
            max_freq: 6_000_000_000,
            sample_rate: rate as u64,
            connected: false,
            tuner: "USRP B200mini".to_string(),
            max_sample_rate: max_rate as u64,
            gain_db: Some((gain_db * 10.0).round() / 10.0),
        };
        let (
            wire_format,
            num_recv_frames,
            recv_frame_size,
            master_clock_rate,
            clock_source,
            time_source,
            extra_args,
        ) = parse_b200_args(args.trim());
        Self {
            info: Mutex::new(info),
            serial: Mutex::new(serial.trim().to_string()),
            antenna: Mutex::new(antenna.trim().to_string()),
            baseband_filter_hz: Mutex::new(None),
            wire_format: Mutex::new(wire_format),
            num_recv_frames: Mutex::new(num_recv_frames),
            recv_frame_size: Mutex::new(recv_frame_size),
            master_clock_rate: Mutex::new(master_clock_rate),
            clock_source: Mutex::new(clock_source),
            time_source: Mutex::new(time_source),
            uhd_args: extra_args,
            gain_db: Mutex::new(gain_db),
            dsp: Arc::new(Mutex::new(Dsp::new(rate))),
            conn: tokio::sync::Mutex::new(None),
            frames: tokio::sync::Mutex::new(None),
            reader: Mutex::new(None),
            opened: AtomicBool::new(false),
            faulted: AtomicBool::new(false),
            wideband_iq: AtomicBool::new(false),
            want_iq_cu8: AtomicBool::new(false),
            last_error: Mutex::new(String::new()),
            sr_atomic: AtomicU64::new(rate as u64),
            bridge: None,
        }
    }

    pub fn normalize_sample_rate(hz: u64) -> u32 {
        hz.clamp(1_000_000, b200_max_rate() as u64) as u32
    }

    fn set_error(&self, msg: String) -> String {
        *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = msg.clone();
        msg
    }

    fn apply_b200_hello(&self, hello: &str) {
        let kv = parse_kv(hello);
        if let Some(v) = kv.get("rate").and_then(|s| s.parse::<f64>().ok()) {
            if v.is_finite() && v > 0.0 {
                let actual = (v.round() as u32).clamp(1_000_000, b200_max_rate());
                self.sr_atomic.store(actual as u64, Ordering::Relaxed);
                let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
                dsp.sample_rate = actual;
                dsp.reset_tails();
                dsp.reset_filters();
                dsp.fast_key = None;
                dsp.fast_stages.clear();
            }
        }
        if let Some(v) = kv.get("freq").and_then(|s| s.parse::<f64>().ok()) {
            if v.is_finite() && v > 0.0 {
                self.dsp.lock().unwrap_or_else(|e| e.into_inner()).freq = v.round() as u64;
            }
        }
        if let Some(v) = kv.get("gain").and_then(|s| s.parse::<f64>().ok()) {
            if v.is_finite() {
                *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = v;
            }
        }
        if let Some(v) = kv.get("antenna") {
            *self.antenna.lock().unwrap_or_else(|e| e.into_inner()) = v.clone();
        }
        if let Some(v) = kv.get("serial") {
            if !v.is_empty() {
                *self.serial.lock().unwrap_or_else(|e| e.into_inner()) = v.clone();
            }
        }
        let product = kv.get("product").cloned().unwrap_or_default();
        {
            let mut info = self.info.lock().unwrap_or_else(|e| e.into_inner());
            info.connected = true;
            info.sample_rate = self.sr_atomic.load(Ordering::Relaxed);
            info.gain_db = Some((*self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) * 10.0).round() / 10.0);
            if !product.is_empty() {
                info.name = if product.to_uppercase().starts_with("USRP") {
                    product.clone()
                } else {
                    format!("USRP {product}")
                };
                info.tuner = product;
            }
        }
    }

    async fn open_native(
        &self,
        lib_path: &Path,
        rate: u32,
        freq: u64,
        gain: f64,
        serial: &str,
        antenna: &str,
        filter: Option<u32>,
        effective_args: &str,
    ) -> Result<(), String> {
        let c_serial = CString::new(serial).map_err(|_| "invalid UHD serial".to_string())?;
        let c_args = CString::new(effective_args).map_err(|_| "invalid UHD args".to_string())?;
        let c_antenna = CString::new(antenna).map_err(|_| "invalid UHD antenna".to_string())?;
        let lib = acquire_uhd_library(lib_path)?;
        let abandoned_before = lib.abandoned_sessions();
        let lib_for_open = lib.clone();
        let joined = tokio::task::spawn_blocking(move || {
            big_stack(move || {
                let mut err = [0 as c_char; 1024];
                let handle_ptr = unsafe {
                    (lib_for_open.open)(
                        c_serial.as_ptr(),
                        c_args.as_ptr(),
                        rate as f64,
                        freq as f64,
                        gain,
                        c_antenna.as_ptr(),
                        filter.unwrap_or(0) as f64,
                        err.as_mut_ptr(),
                        err.len() as c_int,
                    )
                };
                let res = if handle_ptr.is_null() {
                    let text = unsafe { CStr::from_ptr(err.as_ptr()) }
                        .to_string_lossy()
                        .trim()
                        .to_string();
                    Err(if text.is_empty() { "UHD open failed".to_string() } else { text })
                } else {
                    Ok(handle_ptr as usize)
                };
                (lib_for_open, res)
            })
        })
        .await;
        let joined = match joined {
            Ok(inner) => inner,
            Err(e) => {
                release_uhd_library(lib, true);
                return Err(format!("UHD open task failed: {e}"));
            }
        };
        let (lib_open, open_res) = match joined {
            Ok(v) => v,
            Err(e) => {
                release_uhd_library(lib, true);
                return Err(format!("UHD open thread failed: {e}"));
            }
        };
        drop(lib_open);
        let handle_addr = match open_res {
            Ok(h) => h,
            Err(e) => {
                let contaminated = lib.abandoned_sessions() > abandoned_before;
                release_uhd_library(lib, contaminated);
                return Err(e);
            }
        };
        let api = lib.api;
        let hello = match tokio::task::spawn_blocking(move || {
            match big_stack(move || native_control(api, handle_addr, "HELLO")) {
                Ok(res) => res,
                Err(e) => Err(e),
            }
        })
        .await
        {
            Ok(Ok(v)) => v,
            Ok(Err(e)) => {
                native_abandon_and_close(lib.api, handle_addr);
                let contaminated = lib.abandoned_sessions() > abandoned_before;
                release_uhd_library(lib, contaminated);
                return Err(e);
            }
            Err(e) => {
                native_abandon_and_close(lib.api, handle_addr);
                let contaminated = lib.abandoned_sessions() > abandoned_before;
                release_uhd_library(lib, contaminated);
                return Err(format!("UHD hello task failed: {e}"));
            }
        };
        let (tx, rx) = tokio::sync::mpsc::channel::<Result<(Vec<u8>, u32), String>>(32);
        let stop = Arc::new(AtomicBool::new(false));
        let stop_thread = stop.clone();
        let max_samples = ((rate as f64 * 0.016) as usize).clamp(1024, 262144);
        let recv_fn = api.recv;
        let thread_res = std::thread::Builder::new()
            .name("sdrscan-uhd-recv".into())
            .stack_size(8 * 1024 * 1024)
            .spawn(move || {
                let mut buf: Vec<i16> = vec![0i16; max_samples * 2];
                while !stop_thread.load(Ordering::Relaxed) {
                    let mut flags: u32 = 0;
                    let n = unsafe {
                        (recv_fn)(
                            handle_addr as *mut c_void,
                            buf.as_mut_ptr() as *mut c_void,
                            max_samples,
                            &mut flags,
                            50,
                        )
                    };
                    if n < 0 || (flags & 2) != 0 {
                        let _ = tx.blocking_send(Err("UHD native stream error".to_string()));
                        break;
                    }
                    if n > 0 {
                        let bytes = unsafe {
                            std::slice::from_raw_parts(buf.as_ptr() as *const u8, n as usize * 4)
                        }
                        .to_vec();
                        if tx.blocking_send(Ok((bytes, flags))).is_err() {
                            break;
                        }
                    }
                }
            });
        let thread = match thread_res {
            Ok(t) => t,
            Err(e) => {
                native_abandon_and_close(api, handle_addr);
                let contaminated = lib.abandoned_sessions() > abandoned_before;
                release_uhd_library(lib, contaminated);
                return Err(format!("cannot start UHD receiver thread: {e}"));
            }
        };
        self.apply_b200_hello(&hello);
        *self.frames.lock().await = Some(rx);
        NATIVE_UHD_SESSIONS.fetch_add(1, Ordering::SeqCst);
        *self.conn.lock().await = Some(B200Conn {
            backend: B200Backend::Native {
                api,
                handle: handle_addr,
                stop,
                thread: Some(thread),
                _lib: lib,
            },
        });
        Ok(())
    }

    async fn open_bridge_external(
        &self,
        host: &str,
        port: u16,
        rate: u32,
        freq: u64,
        gain: f64,
        antenna: &str,
        filter: Option<u32>,
    ) -> Result<(), String> {
        let mut ctrl = tokio::time::timeout(
            Duration::from_secs(5),
            TcpStream::connect((host, port)),
        )
        .await
        .map_err(|_| "B200 bridge control connect timeout".to_string())?
        .map_err(|e| format!("B200 bridge control connect: {e}"))?;
        let data = tokio::time::timeout(
            Duration::from_secs(5),
            TcpStream::connect((host, port.saturating_add(1))),
        )
        .await
        .map_err(|_| "B200 bridge data connect timeout".to_string())?
        .map_err(|e| format!("B200 bridge data connect: {e}"))?;
        let _ = data.set_nodelay(true);
        let (mut data_read, _data_write) = data.into_split();
        let (tx, rx) = tokio::sync::mpsc::channel::<Result<(Vec<u8>, u32), String>>(64);
        let reader_handle = tokio::spawn(async move {
            let _keep_write = _data_write;
            loop {
                let mut header = [0u8; 16];
                match tokio::time::timeout(
                    Duration::from_secs(3),
                    data_read.read_exact(&mut header),
                )
                .await
                {
                    Err(_) => {
                        let _ = tx.send(Err("B200 stream timeout".to_string())).await;
                        break;
                    }
                    Ok(Err(e)) => {
                        let _ = tx
                            .send(Err(format!("B200 bridge closed data stream: {e}")))
                            .await;
                        break;
                    }
                    Ok(Ok(_)) => {}
                }
                if &header[0..4] != b"UHDB" {
                    let _ = tx
                        .send(Err("B200 bridge sent an invalid frame".to_string()))
                        .await;
                    break;
                }
                let samples = u32::from_le_bytes([header[4], header[5], header[6], header[7]]);
                let flags = u32::from_le_bytes([header[8], header[9], header[10], header[11]]);
                if samples > 4_000_000 {
                    let _ = tx.send(Err("B200 bridge frame too large".to_string())).await;
                    break;
                }
                let mut payload = vec![0u8; samples as usize * 4];
                if samples > 0 {
                    match tokio::time::timeout(
                        Duration::from_secs(2),
                        data_read.read_exact(&mut payload),
                    )
                    .await
                    {
                        Err(_) => {
                            let _ = tx
                                .send(Err("B200 stream payload timeout".to_string()))
                                .await;
                            break;
                        }
                        Ok(Err(e)) => {
                            let _ = tx
                                .send(Err(format!("B200 bridge closed data stream: {e}")))
                                .await;
                            break;
                        }
                        Ok(Ok(_)) => {}
                    }
                }
                if flags & 2 != 0 {
                    let _ = tx.send(Err("UHD stream error".to_string())).await;
                    break;
                }
                if tx.send(Ok((payload, flags))).await.is_err() {
                    break;
                }
            }
        });
        *self.reader.lock().unwrap_or_else(|e| e.into_inner()) = Some(reader_handle);
        *self.frames.lock().await = Some(rx);
        let mut ctrl_buf = Vec::new();
        let hello = match b200_read_reply(&mut ctrl, &mut ctrl_buf, 10000).await {
            Ok(v) => v,
            Err(e) => return Err(e),
        };
        self.apply_b200_hello(&hello);
        let mut conn = B200Conn {
            backend: B200Backend::Bridge {
                ctrl,
                ctrl_buf,
            },
        };
        let rate_reply = b200_ctrl_request(&mut conn, &format!("RATE {rate}")).await?;
        let freq_reply = b200_ctrl_request(&mut conn, &format!("TUNE {freq}")).await?;
        let gain_reply = b200_ctrl_request(&mut conn, &format!("GAIN {gain:.3}")).await?;
        if !antenna.trim().is_empty() {
            let _ = b200_ctrl_request(&mut conn, &format!("ANTENNA {}", antenna.trim())).await;
        }
        if let Some(hz) = filter {
            let _ = b200_ctrl_request(&mut conn, &format!("BANDWIDTH {hz}")).await;
        }
        let first_num = |s: &str| -> Option<String> {
            s.split_whitespace()
                .next()
                .and_then(|v| v.parse::<f64>().ok())
                .filter(|v| v.is_finite())
                .map(|v| format!("{v:.3}"))
        };
        let actual_rate = first_num(&rate_reply).unwrap_or_else(|| rate.to_string());
        let actual_freq = first_num(&freq_reply).unwrap_or_else(|| freq.to_string());
        let actual_gain = first_num(&gain_reply).unwrap_or_else(|| format!("{gain:.3}"));
        self.apply_b200_hello(&format!(
            "rate={actual_rate} freq={actual_freq} gain={actual_gain}"
        ));
        *self.conn.lock().await = Some(conn);
        Ok(())
    }

    async fn close_impl(&self) -> Result<(), String> {
        let reader_handle = self
            .reader
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        if let Some(handle) = reader_handle {
            handle.abort();
            let _ = handle.await;
        }
        *self.frames.lock().await = None;
        let conn = self.conn.lock().await.take();
        if let Some(conn) = conn {
            match conn.backend {
                B200Backend::Bridge { mut ctrl, .. } => {
                    let _ = tokio::time::timeout(
                        Duration::from_millis(600),
                        ctrl.write_all(b"QUIT\n"),
                    )
                    .await;
                }
                B200Backend::Native { api, handle, stop, thread, _lib: lib } => {
                    let abandoned_before = lib.abandoned_sessions();
                    stop.store(true, Ordering::SeqCst);
                    let mut joined = true;
                    if let Some(t) = thread {
                        let wait = tokio::task::spawn_blocking(move || {
                            let _ = t.join();
                        });
                        joined = tokio::time::timeout(Duration::from_secs(3), wait)
                            .await
                            .is_ok();
                    }
                    let faulted = self.faulted.swap(false, Ordering::SeqCst) || !joined;
                    if faulted {
                        if let Some(abandon) = api.abandon {
                            unsafe { abandon(handle as *mut c_void) };
                        }
                    }
                    if joined {
                        unsafe { (api.close)(handle as *mut c_void) };
                    }
                    // When the receiver thread is still stuck inside a UHD call we
                    // deliberately leak the abandoned session rather than delete
                    // objects it is still using.  A library that abandoned a session
                    // is never reused or unloaded; a clean one goes back to the pool.
                    let contaminated = faulted || lib.abandoned_sessions() > abandoned_before;
                    release_uhd_library(lib, contaminated);
                    NATIVE_UHD_SESSIONS.fetch_sub(1, Ordering::SeqCst);
                }
            }
        }
        self.faulted.store(false, Ordering::SeqCst);
        self.opened.store(false, Ordering::SeqCst);
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.freq = 0;
            dsp.offset_hz = 0;
            dsp.mix_phase = 0.0;
            dsp.reset_tails();
            dsp.reset_filters();
            dsp.fast_key = None;
            dsp.fast_stages.clear();
        }
        self.info
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .connected = false;
        Ok(())
    }

    fn effective_uhd_args(&self) -> String {
        let mut parts: Vec<String> = Vec::new();
        if !self.uhd_args.is_empty() {
            parts.push(self.uhd_args.clone());
        }
        let wire = self
            .wire_format
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if !wire.is_empty() && wire != "sc16" {
            parts.push(format!("otw_format={wire}"));
        }
        if let Some(frames) = *self
            .num_recv_frames
            .lock()
            .unwrap_or_else(|e| e.into_inner())
        {
            parts.push(format!("num_recv_frames={frames}"));
        }
        if let Some(size) = *self
            .recv_frame_size
            .lock()
            .unwrap_or_else(|e| e.into_inner())
        {
            parts.push(format!("recv_frame_size={size}"));
        }
        if let Some(mcr) = *self
            .master_clock_rate
            .lock()
            .unwrap_or_else(|e| e.into_inner())
        {
            parts.push(format!("master_clock_rate={mcr}"));
        }
        let clock = self
            .clock_source
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if !clock.is_empty() && clock != "internal" {
            parts.push(format!("clock_source={clock}"));
        }
        let time = self
            .time_source
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if !time.is_empty() && time != "internal" {
            parts.push(format!("time_source={time}"));
        }
        parts.join(",")
    }

    async fn restart_with_options(&self) -> bool {
        if !self.opened.load(Ordering::SeqCst) {
            return true;
        }
        let freq = {
            let dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.freq
        };
        let _ = self.close_impl().await;
        if freq > 0 {
            self.dsp.lock().unwrap_or_else(|e| e.into_inner()).freq = freq;
        }
        self.open().await.is_ok()
    }

    async fn read_frame(&self) -> Result<(Vec<u8>, u32), String> {
        let res = {
            let mut guard = self.frames.lock().await;
            let Some(rx) = guard.as_mut() else {
                return Err("B200 device is not open".to_string());
            };
            match tokio::time::timeout(Duration::from_secs(3), rx.recv()).await {
                Err(_) => Err("B200 stream timeout".to_string()),
                Ok(Some(Ok(frame))) => Ok(frame),
                Ok(Some(Err(e))) => Err(e),
                Ok(None) => Err("UHD native data stream closed".to_string()),
            }
        };
        if res.is_err() {
            self.faulted.store(true, Ordering::SeqCst);
        }
        res
    }
}

#[async_trait]
impl SdrDevice for B200Device {
    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }
    fn sample_rate(&self) -> u32 {
        self.sr_atomic.load(Ordering::Relaxed) as u32
    }
    fn normalize_sample_rate(&self, hz: u32) -> u32 {
        B200Device::normalize_sample_rate(hz as u64)
    }
    fn last_error(&self) -> String {
        self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }
    fn set_compute_mode(&self, mode: &str) {
        let value = {
            let m = mode.trim().to_lowercase();
            if m == "spectrum" || m == "skip" { m } else { "full".to_string() }
        };
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        dsp.emit_psd_db = true;
        if dsp.compute_mode == value {
            return;
        }
        dsp.compute_mode = value.clone();
        if value == "full" {
            dsp.reset_tails();
        }
    }
    fn set_wideband_iq_enabled(&self, enabled: bool) {
        self.wideband_iq.store(enabled, Ordering::Relaxed);
    }
    fn set_iq_recording_enabled(&self, enabled: bool) {
        // Only build the cu8 tap while an IQ recording / UVD actually needs it.
        self.want_iq_cu8.store(enabled, Ordering::SeqCst);
    }
    fn gain_max_db(&self) -> f64 {
        76.0
    }

    async fn open(&self) -> Result<(), String> {
        if self.opened.load(Ordering::SeqCst) {
            return Ok(());
        }
        let res: Result<(), String> = async {
            let rate = self.sample_rate();
            let freq = {
                let dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
                if dsp.freq > 0 { dsp.freq } else { 100_000_000 }
            };
            let gain = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
            let serial = self.serial.lock().unwrap_or_else(|e| e.into_inner()).clone();
            let antenna = self.antenna.lock().unwrap_or_else(|e| e.into_inner()).clone();
            let filter = *self
                .baseband_filter_hz
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let effective_args = self.effective_uhd_args();
            if let Some((host, port)) = self.bridge.clone() {
                let _ = serial;
                self.open_bridge_external(&host, port, rate, freq, gain, &antenna, filter)
                    .await?;
                return Ok(());
            }
            let lib_path = find_uhd_library().ok_or_else(|| {
                "USRP B200mini requires the sdrscan-uhd shared library next to the server"
                    .to_string()
            })?;
            self.open_native(
                &lib_path,
                rate,
                freq,
                gain,
                &serial,
                &antenna,
                filter,
                &effective_args,
            )
            .await?;
            return Ok(());
        }
        .await;
        if let Err(e) = res {
            let _ = self.close_impl().await;
            return Err(self.set_error(e));
        }
        self.opened.store(true, Ordering::SeqCst);
        self.last_error
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clear();
        let info = self.info();
        eprintln!(
            "[tuners] connected to UHD USRP: {} (serial {}, {:.3} MS/s)",
            info.name,
            self.serial.lock().unwrap_or_else(|e| e.into_inner()),
            info.sample_rate as f64 / 1e6
        );
        Ok(())
    }

    async fn close(&self) -> Result<(), String> {
        self.close_impl().await
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        let hw_change = {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            if dsp.mode != mode {
                dsp.deemph = 0.0;
                dsp.base_tail.clear();
                dsp.fused_tail.clear();
                dsp.fused_pos = 0;
                dsp.mode = mode.to_string();
            }
            let changed = freq != dsp.freq || dsp.freq == 0;
            if !changed && dsp.offset_hz == 0 {
                return Ok(());
            }
            dsp.freq = freq;
            dsp.offset_hz = 0;
            dsp.mix_phase = 0.0;
            dsp.iq_tail.clear();
            dsp.decim_tail.clear();
            dsp.fused_tail.clear();
            dsp.fused_pos = 0;
            dsp.base_tail.clear();
            if changed {
                dsp.reset_filters();
            }
            changed
        };
        if hw_change {
            let mut guard = self.conn.lock().await;
            if let Some(conn) = guard.as_mut() {
                let reply = match b200_ctrl_request(conn, &format!("TUNE {freq}")).await {
                    Ok(v) => v,
                    Err(e) => {
                        self.faulted.store(true, Ordering::SeqCst);
                        return Err(e);
                    }
                };
                if let Some(actual) = reply
                    .split_whitespace()
                    .next()
                    .and_then(|s| s.parse::<f64>().ok())
                {
                    if actual.is_finite() && actual > 0.0 {
                        self.dsp.lock().unwrap_or_else(|e| e.into_inner()).freq = actual.round() as u64;
                    }
                }
            }
        }
        Ok(())
    }

    fn set_spectrum_bins(&self, bins: usize) {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if (128..=4096).contains(&bins) && bins.is_power_of_two() && bins != dsp.bins {
            dsp.bins = bins;
            dsp.reset_filters();
        }
    }
    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(a) = avg {
            let v = a.clamp(1, 12);
            if v != dsp.wf_avg {
                dsp.wf_avg = v;
            }
        }
        if let Some(f) = flatten {
            dsp.wf_flatten = f;
        }
    }
    fn set_spectrum_fps(&self, fps: &str) {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let text = fps.trim().to_lowercase();
        if text.is_empty() || text == "auto" || text == "0" || text == "none" || text == "off" {
            dsp.spectrum_min_interval = 0.0;
        } else if let Ok(v) = text.parse::<f64>() {
            if v > 0.0 {
                dsp.spectrum_min_interval = (1.0 / v - 0.006).max(0.010);
            }
        }
    }
    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let mut changed = false;
        if let Some(w) = window {
            let nw = crate::config::normalize_filter_window(w);
            if nw != dsp.filter_window {
                dsp.filter_window = nw;
                changed = true;
            }
        }
        if let Some(o) = order {
            let no = crate::config::normalize_filter_order(Some(&serde_json::json!(o)));
            if no != dsp.filter_order {
                dsp.filter_order = no;
                changed = true;
            }
        }
        if let Some(a) = audio {
            if a != dsp.filter_audio {
                dsp.filter_audio = a;
                changed = true;
            }
        }
        if changed {
            dsp.filter_cache.clear();
            dsp.audio_cache.clear();
            dsp.iq_tail.clear();
            dsp.audio_tail.clear();
            dsp.base_tail.clear();
            dsp.fused_tail.clear();
            dsp.fused_pos = 0;
        }
    }
    fn set_bandwidth(&self, hz: Option<u32>) {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        match hz {
            None => {
                dsp.bandwidth = None;
                dsp.iq_tail.clear();
            }
            Some(v) if (500..=250_000).contains(&v) => {
                dsp.bandwidth = Some(v);
                dsp.iq_tail.clear();
            }
            _ => {}
        }
    }
    fn set_offset(&self, hz: i64) -> bool {
        let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
        let sr = dsp.sample_rate as f64;
        if hz.abs() as f64 > sr * 0.47 {
            return false;
        }
        dsp.offset_hz = hz;
        dsp.mix_phase = 0.0;
        true
    }
    async fn set_gain(&self, db: Option<f64>) -> bool {
        let value = match db {
            Some(v) if v.is_finite() => v.clamp(0.0, 76.0),
            Some(_) => return false,
            None => 40.0,
        };
        let mut guard = self.conn.lock().await;
        if let Some(conn) = guard.as_mut() {
            match b200_ctrl_request(conn, &format!("GAIN {value:.3}")).await {
                Ok(reply) => {
                    if let Some(actual) = reply
                        .split_whitespace()
                        .next()
                        .and_then(|s| s.parse::<f64>().ok())
                    {
                        if actual.is_finite() {
                            *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = actual;
                            self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db =
                                Some((actual * 10.0).round() / 10.0);
                            return true;
                        }
                    }
                }
                Err(e) => {
                    self.faulted.store(true, Ordering::SeqCst);
                    self.set_error(e);
                    return false;
                }
            }
            return false;
        }
        *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = value;
        self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db =
            Some((value * 10.0).round() / 10.0);
        true
    }
    fn gain_profile(&self) -> Option<GainProfile> {
        let gain = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        let lna_choices = (0..=76).map(|v| v as f64).collect();
        Some(GainProfile {
            lna_db: gain,
            vga_db: 0.0,
            amp: false,
            lna_choices,
            vga_min: 0.0,
            vga_max: 0.0,
            vga_step: 1.0,
            vga_supported: false,
            amp_supported: false,
        })
    }
    async fn set_gain_profile(
        &self,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        let _ = (vga_db, amp); // single RF gain stage, no separate VGA/amp
        let Some(value) = lna_db else {
            return true;
        };
        if !value.is_finite() {
            return false;
        }
        let target = value.round().clamp(0.0, 76.0);
        self.set_gain(Some(target)).await
    }
    fn hardware_options(&self) -> Option<Value> {
        let filter = *self
            .baseband_filter_hz
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let bridge = self.bridge.is_some();
        Some(json!({
            "antenna": *self.antenna.lock().unwrap_or_else(|e| e.into_inner()),
            "antenna_supported": true,
            "antenna_options": ["TX/RX", "RX2"],
            "baseband_filter_hz": filter,
            "baseband_filter_supported": true,
            "baseband_filter_choices": B200_FILTER_CHOICES,
            "wire_format": *self.wire_format.lock().unwrap_or_else(|e| e.into_inner()),
            "wire_format_supported": !bridge,
            "wire_format_options": B200_WIRE_FORMATS,
            "num_recv_frames": *self.num_recv_frames.lock().unwrap_or_else(|e| e.into_inner()),
            "num_recv_frames_supported": !bridge,
            "num_recv_frames_options": B200_NUM_RECV_FRAMES_OPTIONS,
            "recv_frame_size": *self.recv_frame_size.lock().unwrap_or_else(|e| e.into_inner()),
            "recv_frame_size_supported": !bridge,
            "recv_frame_size_options": B200_RECV_FRAME_SIZE_OPTIONS,
            "master_clock_rate": *self.master_clock_rate.lock().unwrap_or_else(|e| e.into_inner()),
            "master_clock_rate_supported": !bridge,
            "master_clock_rate_min": B200_MASTER_CLOCK_MIN,
            "master_clock_rate_max": B200_MASTER_CLOCK_MAX,
            "master_clock_rate_choices": B200_MASTER_CLOCK_CHOICES,
            "clock_source": *self.clock_source.lock().unwrap_or_else(|e| e.into_inner()),
            "clock_source_supported": !bridge,
            "clock_source_options": B200_CLOCK_SOURCES,
            "time_source": *self.time_source.lock().unwrap_or_else(|e| e.into_inner()),
            "time_source_supported": !bridge,
            "time_source_options": B200_TIME_SOURCES,
            "serial": *self.serial.lock().unwrap_or_else(|e| e.into_inner()),
            "max_sample_rate": b200_max_rate() as u64,
        }))
    }
    async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
        let name = key.trim().to_ascii_lowercase();
        if self.bridge.is_some()
            && matches!(
                name.as_str(),
                "wire_format"
                    | "otw_format"
                    | "usb_format"
                    | "num_recv_frames"
                    | "recv_frame_size"
                    | "master_clock_rate"
                    | "clock_source"
                    | "time_source"
            )
        {
            return false;
        }
        if matches!(name.as_str(), "antenna" | "rx_antenna") {
            let Some(text) = value.as_str().map(|s| s.trim()) else {
                return false;
            };
            if text != "TX/RX" && text != "RX2" {
                return false;
            }
            if *self.antenna.lock().unwrap_or_else(|e| e.into_inner()) == text {
                return true;
            }
            let mut guard = self.conn.lock().await;
            if let Some(conn) = guard.as_mut() {
                match b200_ctrl_request(conn, &format!("ANTENNA {text}")).await {
                    Ok(reply) => {
                        let actual = reply.split_whitespace().next().unwrap_or(text).to_string();
                        *self.antenna.lock().unwrap_or_else(|e| e.into_inner()) = actual;
                    }
                    Err(e) => {
                        self.faulted.store(true, Ordering::SeqCst);
                        self.set_error(e);
                        return false;
                    }
                }
            } else {
                *self.antenna.lock().unwrap_or_else(|e| e.into_inner()) = text.to_string();
            }
            return true;
        }
        if matches!(name.as_str(), "baseband_filter_hz" | "bandwidth_hz") {
            let is_auto = value.is_null()
                || value
                    .as_str()
                    .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                    .unwrap_or(false)
                || value.as_f64().map(|v| v == 0.0).unwrap_or(false);
            let parsed: Option<u32> = if is_auto {
                None
            } else {
                let Some(raw) = parse_option_i64(value, B200_FILTER_MIN, B200_FILTER_MAX) else {
                    return false;
                };
                Some(
                    *B200_FILTER_CHOICES
                        .iter()
                        .min_by_key(|hz| ((**hz as i64) - raw).abs())
                        .unwrap_or(&B200_FILTER_CHOICES[0]),
                )
            };
            let previous = *self
                .baseband_filter_hz
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if parsed == previous {
                return true;
            }
            *self
                .baseband_filter_hz
                .lock()
                .unwrap_or_else(|e| e.into_inner()) = parsed;
            let mut guard = self.conn.lock().await;
            if let Some(conn) = guard.as_mut() {
                let command = match parsed {
                    Some(hz) => format!("BANDWIDTH {hz}"),
                    None => "BANDWIDTH auto".to_string(),
                };
                if let Err(e) = b200_ctrl_request(conn, &command).await {
                    self.faulted.store(true, Ordering::SeqCst);
                    *self
                        .baseband_filter_hz
                        .lock()
                        .unwrap_or_else(|e| e.into_inner()) = previous;
                    self.set_error(e);
                    return false;
                }
            }
            self.dsp
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .reset_filters();
            return true;
        }
        if matches!(name.as_str(), "wire_format" | "otw_format" | "usb_format") {
            let Some(text) = value.as_str() else {
                return false;
            };
            let wire = text.trim().to_ascii_lowercase();
            if !B200_WIRE_FORMATS.contains(&wire.as_str()) {
                return false;
            }
            let previous = self
                .wire_format
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .clone();
            if wire == previous {
                return true;
            }
            *self.wire_format.lock().unwrap_or_else(|e| e.into_inner()) = wire;
            if !self.restart_with_options().await {
                *self.wire_format.lock().unwrap_or_else(|e| e.into_inner()) = previous;
                return false;
            }
            return true;
        }
        if matches!(name.as_str(), "num_recv_frames" | "recv_frame_size") {
            let is_auto = value.is_null()
                || value
                    .as_str()
                    .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                    .unwrap_or(false);
            let parsed: Option<u32> = if is_auto {
                Some(if name == "num_recv_frames" {
                    B200_DEFAULT_NUM_RECV_FRAMES
                } else {
                    B200_DEFAULT_RECV_FRAME_SIZE
                })
            } else if name == "num_recv_frames" {
                match parse_option_i64(value, 1, 4096) {
                    Some(v) => Some(v as u32),
                    None => return false,
                }
            } else {
                match parse_option_i64(value, 512, 32768) {
                    Some(v) if (v as u32) <= B200_MAX_RECV_FRAME_SIZE => Some(v as u32),
                    _ => return false,
                }
            };
            if name == "num_recv_frames" {
                let previous = *self
                    .num_recv_frames
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                if parsed == previous {
                    return true;
                }
                *self.num_recv_frames.lock().unwrap_or_else(|e| e.into_inner()) = parsed;
                if !self.restart_with_options().await {
                    *self.num_recv_frames.lock().unwrap_or_else(|e| e.into_inner()) = previous;
                    return false;
                }
            } else {
                let previous = *self
                    .recv_frame_size
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                if parsed == previous {
                    return true;
                }
                *self.recv_frame_size.lock().unwrap_or_else(|e| e.into_inner()) = parsed;
                if !self.restart_with_options().await {
                    *self.recv_frame_size.lock().unwrap_or_else(|e| e.into_inner()) = previous;
                    return false;
                }
            }
            return true;
        }
        if name == "master_clock_rate" {
            let is_auto = value.is_null()
                || value
                    .as_str()
                    .map(|s| matches!(s.trim().to_ascii_lowercase().as_str(), "" | "auto" | "0"))
                    .unwrap_or(false)
                || value.as_f64().map(|v| v == 0.0).unwrap_or(false);
            let parsed: Option<u32> = if is_auto {
                None
            } else {
                match parse_option_i64(
                    value,
                    B200_MASTER_CLOCK_MIN as i64,
                    B200_MASTER_CLOCK_MAX as i64,
                ) {
                    Some(v) => Some(v as u32),
                    None => return false,
                }
            };
            let previous = *self
                .master_clock_rate
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if parsed == previous {
                return true;
            }
            *self
                .master_clock_rate
                .lock()
                .unwrap_or_else(|e| e.into_inner()) = parsed;
            if !self.restart_with_options().await {
                *self
                    .master_clock_rate
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = previous;
                return false;
            }
            return true;
        }
        if matches!(name.as_str(), "clock_source" | "time_source") {
            let Some(text) = value.as_str() else {
                return false;
            };
            let source = text.trim().to_ascii_lowercase();
            let allowed = if name == "clock_source" {
                &B200_CLOCK_SOURCES[..]
            } else {
                &B200_TIME_SOURCES[..]
            };
            if !allowed.contains(&source.as_str()) {
                return false;
            }
            let field = if name == "clock_source" {
                &self.clock_source
            } else {
                &self.time_source
            };
            let previous = field.lock().unwrap_or_else(|e| e.into_inner()).clone();
            if source == previous {
                return true;
            }
            *field.lock().unwrap_or_else(|e| e.into_inner()) = source;
            if !self.restart_with_options().await {
                *field.lock().unwrap_or_else(|e| e.into_inner()) = previous;
                return false;
            }
            return true;
        }
        false
    }
    async fn set_sample_rate(&self, hz: u32) -> bool {
        if !(1_000_000..=b200_max_rate()).contains(&hz) {
            return false;
        }
        let mut actual = hz;
        let mut guard = self.conn.lock().await;
        if let Some(conn) = guard.as_mut() {
            match b200_ctrl_request(conn, &format!("RATE {hz}")).await {
                Ok(reply) => {
                    if let Some(v) = reply
                        .split_whitespace()
                        .next()
                        .and_then(|s| s.parse::<f64>().ok())
                    {
                        if v.is_finite() && v > 0.0 {
                            actual = (v.round() as u32).clamp(1_000_000, b200_max_rate());
                        }
                    }
                }
                Err(e) => {
                    self.faulted.store(true, Ordering::SeqCst);
                    self.set_error(e);
                    return false;
                }
            }
        }
        drop(guard);
        {
            let mut dsp = self.dsp.lock().unwrap_or_else(|e| e.into_inner());
            dsp.sample_rate = actual;
            dsp.reset_tails();
            dsp.reset_filters();
            dsp.fast_key = None;
            dsp.fast_stages.clear();
        }
        self.sr_atomic.store(actual as u64, Ordering::Relaxed);
        self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate = actual as u64;
        true
    }
    async fn read(&self) -> Result<AudioChunk, String> {
        if !self.opened.load(Ordering::SeqCst) {
            return Err("B200 device is not open".to_string());
        }
        let payload = loop {
            let (payload, _flags) = self.read_frame().await?;
            if !payload.is_empty() {
                break payload;
            }
        };
        let wideband = self.wideband_iq.load(Ordering::Relaxed);
        let want_cu8 = self.want_iq_cu8.load(Ordering::Relaxed);
        let dsp = self.dsp.clone();
        tokio::task::spawn_blocking(move || {
            let samples = payload.len() / 4;
            if samples == 0 {
                return Err("B200 stream empty".to_string());
            }
            let mut iq = Vec::with_capacity(samples);
            let mut sum_re = 0.0f64;
            let mut sum_im = 0.0f64;
            for chunk in payload.chunks_exact(4) {
                let i = i16::from_le_bytes([chunk[0], chunk[1]]) as f32 / 32768.0;
                let q = i16::from_le_bytes([chunk[2], chunk[3]]) as f32 / 32768.0;
                sum_re += i as f64;
                sum_im += q as f64;
                iq.push(Complex32::new(i, q));
            }
            let mr = (sum_re / samples as f64) as f32;
            let mi = (sum_im / samples as f64) as f32;
            // Record the same DC-free IQ the live spectrum/demodulator uses,
            // otherwise the saved cu8 gets a centre LO spike the panorama
            // never shows (wrong signal vs what is seen on screen).
            let mut cu8 = if want_cu8 {
                Vec::with_capacity(samples * 2)
            } else {
                Vec::new()
            };
            for c in iq.iter_mut() {
                c.re -= mr;
                c.im -= mi;
                if want_cu8 {
                    // Round-to-nearest without f32::round(): add 0.5 before the
                    // truncating cast (truncation alone shifts the file by
                    // -0.5 LSB, which shows as a +25 dB centre spike in IQ view).
                    cu8.push((c.re * 127.5 + 128.0).clamp(0.0, 255.0) as u8);
                    cu8.push((c.im * 127.5 + 128.0).clamp(0.0, 255.0) as u8);
                }
            }
            let mut guard = dsp.lock().unwrap_or_else(|e| e.into_inner());
            let mut out = guard.demod_iq(&iq, true, wideband);
            if out.spectrum.is_some() {
                out.spectrum_bins = guard.bins;
            }
            if want_cu8 {
                out.iq_cu8 = Some(cu8);
            }
            if wideband {
                out.raw_iq = Some(Arc::new(iq));
                out.raw_iq_scale = 1.0;
            }
            Ok(out)
        })
        .await
        .map_err(|e| format!("B200 worker failed: {e}"))?
    }
    async fn skip(&self) -> Result<(), String> {
        let _ = self.read_frame().await?;
        Ok(())
    }
    async fn drain(&self) -> Result<usize, String> {
        let _ = self;
        Ok(0)
    }
}

// Keep AtomicU64 import used
#[allow(dead_code)]
fn _unused() {
    let _ = AtomicU64::new(0);
}

#[cfg(test)]
mod b200_option_tests {
    use super::*;
    use crate::tuners::base::SdrDevice;

    #[tokio::test]
    async fn b200_exposes_gain_antenna_and_filter_options() {
        let dev = B200Device::with_options(
            "32794A5", 8_000_000, "b200-test", Some(40.0), "RX2", "",
        );
        let gp = dev.gain_profile().expect("B200 gain profile");
        assert_eq!(gp.lna_choices.len(), 77);
        assert_eq!(gp.lna_choices[76], 76.0);
        assert!(!gp.vga_supported);
        assert!(!gp.amp_supported);

        assert!(dev.set_gain_profile(Some(55.4), None, None).await);
        let gp = dev.gain_profile().unwrap();
        assert_eq!(gp.lna_db, 55.0);
        assert_eq!(dev.info().gain_db, Some(55.0));

        assert!(dev.set_hardware_option("antenna", &json!("TX/RX")).await);
        assert!(dev
            .set_hardware_option("baseband_filter_hz", &json!(16_000_000))
            .await);
        let hw = dev.hardware_options().expect("B200 hardware options");
        assert_eq!(hw["antenna"], "TX/RX");
        assert_eq!(hw["antenna_supported"], true);
        assert_eq!(hw["baseband_filter_hz"], 16_000_000);
        assert_eq!(hw["baseband_filter_supported"], true);
        assert!(hw["baseband_filter_choices"]
            .as_array()
            .unwrap()
            .contains(&json!(16_000_000)));

        assert!(!dev.set_hardware_option("antenna", &json!("BAD")).await);
        assert!(!dev
            .set_hardware_option("baseband_filter_hz", &json!(100_000.0))
            .await);
        assert!(dev
            .set_hardware_option("baseband_filter_hz", &Value::Null)
            .await);
        assert!(dev.hardware_options().unwrap()["baseband_filter_hz"].is_null());

        // Platform-safe USB defaults: 16x8176 on Windows, 256x16384 on Linux.
        let hw = dev.hardware_options().unwrap();
        assert_eq!(hw["wire_format"], "sc12");
        assert_eq!(hw["num_recv_frames"], B200_DEFAULT_NUM_RECV_FRAMES);
        assert_eq!(hw["recv_frame_size"], B200_DEFAULT_RECV_FRAME_SIZE);
        assert!(dev
            .set_hardware_option("wire_format", &json!("sc8"))
            .await);
        assert!(dev
            .set_hardware_option("num_recv_frames", &json!(512))
            .await);
        let test_frame_size = if cfg!(windows) { 12280 } else { 16360 };
        assert!(dev
            .set_hardware_option("recv_frame_size", &json!(test_frame_size))
            .await);
        let hw = dev.hardware_options().unwrap();
        assert_eq!(hw["wire_format"], "sc8");
        assert_eq!(hw["num_recv_frames"], 512);
        assert_eq!(hw["recv_frame_size"], test_frame_size);
        assert!(dev
            .hardware_options()
            .unwrap()["num_recv_frames_options"]
            .as_array()
            .unwrap()
            .contains(&json!(1024)));
        assert!(dev
            .set_hardware_option("num_recv_frames", &Value::Null)
            .await);
        assert!(dev
            .set_hardware_option("recv_frame_size", &Value::Null)
            .await);
        let hw = dev.hardware_options().unwrap();
        assert_eq!(hw["num_recv_frames"], B200_DEFAULT_NUM_RECV_FRAMES);
        assert_eq!(hw["recv_frame_size"], B200_DEFAULT_RECV_FRAME_SIZE);
        assert!(!dev
            .set_hardware_option("wire_format", &json!("sc99"))
            .await);
        assert!(!dev
            .set_hardware_option("num_recv_frames", &json!(0))
            .await);
    }
}
