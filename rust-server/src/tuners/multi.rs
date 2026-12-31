// SPDX-License-Identifier: GPL-3.0-or-later
//! Multi-receiver panorama: run several SDRs as one wider receiver
//! (port of tuners/multi.py).
//!
//! Every receiver is tuned to its own slice around the common virtual centre.
//! A pump task per receiver keeps its stream flowing and caches the latest raw
//! PSD; the VFO / demodulator reads from whichever receiver covers the tuned
//! frequency, while all receivers contribute their slice to one stitched
//! spectrum frame.
use super::base::{
    AudioChunk, PanoramaFrame, SdrDevice, WidebandSlotEntry, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
use crate::config;
use crate::models::SdrInfo;
use async_trait::async_trait;
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::watch;
use tokio::task::JoinHandle;

pub use crate::uvd::{UVD_FREQ_HZ, UVD_NOMINAL_RATE};
const LEVEL_EMA: f64 = 0.25;
const CENTER_OVERLAP_FRACTION: f64 = 0.25;
const MAX_RATE: u32 = 64_000_000;

type SlotKey = usize;

// ---------------------------------------------------------------------------
// Pure math helpers
// ---------------------------------------------------------------------------
pub fn usable_fraction(driver: &str) -> f64 {
    match driver.to_lowercase().as_str() {
        "sdrplay" => 0.92,
        "rtltcp" => 0.90,
        "fobos" => 0.92,
        "hackrf" => 0.90,
        "b200" => 0.92,
        "mock" => 0.90,
        _ => 0.90,
    }
}

fn py_round(x: f64) -> i64 {
    if !x.is_finite() {
        0
    } else {
        x.round_ties_even() as i64
    }
}

fn round_to(x: f64, digits: i32) -> f64 {
    if !x.is_finite() {
        return x;
    }
    let p = 10f64.powi(digits);
    (x * p).round_ties_even() / p
}

fn round1(x: f64) -> f64 {
    round_to(x, 1)
}

pub fn compute_layout(widths: &[f64], overlap_fraction: f64) -> (Vec<f64>, f64) {
    let widths: Vec<f64> = widths.iter().map(|w| w.max(1.0)).collect();
    let n = widths.len();
    if n == 0 {
        return (Vec::new(), 0.0);
    }
    if n == 1 {
        return (vec![0.0], widths[0] / 2.0);
    }
    let mut x = vec![0.0f64; n];
    if n % 2 == 1 {
        let mut center = 0usize;
        for i in 1..n {
            if widths[i] > widths[center] {
                center = i;
            }
        }
        let mut rest: Vec<usize> = (0..n).filter(|&i| i != center).collect();
        rest.sort_by(|&a, &b| widths[b].total_cmp(&widths[a]));
        let mut left: Vec<usize> = Vec::new();
        let mut right: Vec<usize> = Vec::new();
        let mut lsum = 0.0f64;
        let mut rsum = 0.0f64;
        for i in rest {
            if lsum <= rsum {
                left.push(i);
                lsum += widths[i];
            } else {
                right.push(i);
                rsum += widths[i];
            }
        }
        x[center] = 0.0;
        let mut pos = -widths[center] / 2.0;
        for i in left {
            x[i] = pos - widths[i] / 2.0;
            pos -= widths[i];
        }
        let mut pos = widths[center] / 2.0;
        for i in right {
            x[i] = pos + widths[i] / 2.0;
            pos += widths[i];
        }
    } else {
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_by(|&a, &b| widths[b].total_cmp(&widths[a]));
        let mut left: Vec<usize> = Vec::new();
        let mut right: Vec<usize> = Vec::new();
        let mut lsum = 0.0f64;
        let mut rsum = 0.0f64;
        for i in order {
            if lsum <= rsum {
                left.push(i);
                lsum += widths[i];
            } else {
                right.push(i);
                rsum += widths[i];
            }
        }
        if left.is_empty() || right.is_empty() {
            return (vec![0.0], widths[0] / 2.0);
        }
        let wl = widths[left[0]];
        let wr = widths[right[0]];
        let overlap = overlap_fraction * wl.min(wr);
        let c = (0.0f64).max(((wl + wr) / 2.0 - overlap) / 2.0);

        x[left[0]] = -c;
        let mut edge = -c - widths[left[0]] / 2.0;
        for &i in &left[1..] {
            x[i] = edge - widths[i] / 2.0;
            edge = x[i] - widths[i] / 2.0;
        }
        x[right[0]] = c;
        let mut edge = c + widths[right[0]] / 2.0;
        for &i in &right[1..] {
            x[i] = edge + widths[i] / 2.0;
            edge = x[i] + widths[i] / 2.0;
        }
    }

    // Shift the whole group so the complete stitched union is symmetric
    // around the virtual centre and every usable slice is visible (instead of
    // clipping both sides to the narrower reach on unequal pairs).
    let mut edge_lo = f64::INFINITY;
    let mut edge_hi = f64::NEG_INFINITY;
    for i in 0..n {
        edge_lo = edge_lo.min(x[i] - widths[i] / 2.0);
        edge_hi = edge_hi.max(x[i] + widths[i] / 2.0);
    }
    let mid = (edge_lo + edge_hi) / 2.0;
    for xi in &mut x {
        *xi -= mid;
    }
    (x, (edge_hi - edge_lo) / 2.0)
}

#[derive(Clone, Debug)]
pub struct StitchSlice {
    pub x: f64,
    pub span: f64,
    pub usable: f64,
    pub psd: Vec<f32>,
    pub offset_db: f64,
}

fn sample_psd(psd: &[f64], span: f64, d: &[f64]) -> Vec<f64> {
    let n = psd.len();
    if n == 0 {
        return vec![0.0; d.len()];
    }
    if n == 1 {
        return vec![psd[0]; d.len()];
    }
    let scale = (n as f64 - 1.0) / 2.0;
    let half = span / 2.0;
    d.iter()
        .map(|&dv| {
            let mut pos = (dv / half) * scale + scale;
            if !pos.is_finite() {
                pos = scale;
            }
            pos = pos.clamp(0.0, (n - 1) as f64);
            let lo = pos.floor() as usize;
            let hi = (lo + 1).min(n - 1);
            let frac = pos - lo as f64;
            psd[lo] * (1.0 - frac) + psd[hi] * frac
        })
        .collect()
}

pub fn median(values: &[f64]) -> f64 {
    if values.is_empty() {
        return f64::NAN;
    }
    let mut v: Vec<f64> = values.iter().copied().filter(|x| !x.is_nan()).collect();
    if v.is_empty() {
        return f64::NAN;
    }
    v.sort_by(|a, b| a.total_cmp(b));
    percentile_sorted(&v, 50.0)
}

fn percentile_sorted(sorted: &[f64], q: f64) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return f64::NAN;
    }
    if n == 1 {
        return sorted[0];
    }
    let pos = (q / 100.0) * (n as f64 - 1.0);
    let lo = pos.floor().max(0.0) as usize;
    let hi = pos.ceil().min((n - 1) as f64) as usize;
    let frac = pos - lo as f64;
    sorted[lo] * (1.0 - frac) + sorted[hi] * frac
}

pub fn percentile(values: &[f64], q: f64) -> f64 {
    let mut v: Vec<f64> = values.iter().copied().filter(|x| !x.is_nan()).collect();
    if v.is_empty() {
        return f64::NAN;
    }
    v.sort_by(|a, b| a.total_cmp(b));
    percentile_sorted(&v, q)
}

fn median_f32(values: &[f32]) -> f64 {
    let v: Vec<f64> = values.iter().map(|x| *x as f64).collect();
    median(&v)
}

pub fn psd_noise_density_db(psd: &[f32], span_hz: f64) -> Option<f64> {
    if psd.len() < 2 || !(span_hz > 0.0) {
        return None;
    }
    let bin_hz = span_hz / psd.len() as f64;
    if !(bin_hz > 0.0) {
        return None;
    }
    let value = median_f32(psd) - 10.0 * bin_hz.log10();
    if value.is_finite() { Some(value) } else { None }
}

fn rolling_minmax(values: &[f64], window: usize, want_max: bool) -> Vec<f64> {
    let n = values.len();
    let pad = window / 2;
    let mut out = vec![0.0f64; n];
    for i in 0..n {
        let lo = i.saturating_sub(pad);
        let hi = (i + pad + 1).min(n);
        let mut m = values[lo];
        for &v in &values[lo + 1..hi] {
            if want_max {
                if v > m {
                    m = v;
                }
            } else if v < m {
                m = v;
            }
        }
        out[i] = m;
    }
    out
}

fn flatten_baseline(db: &[f64]) -> Vec<f64> {
    let n = db.len();
    if n < 8 {
        return db.to_vec();
    }
    let mut window = std::cmp::max(5, (n / 8) | 1);
    window = window.min(if n % 2 == 1 { n } else { n - 1 });
    if window < 3 {
        return db.to_vec();
    }
    let low = rolling_minmax(db, window, false);
    rolling_minmax(&low, window, true)
}

pub fn stitch_psd(slices: &[StitchSlice], half_span: f64, out_bins: usize, flatten: bool) -> Vec<u8> {
    let out_bins = out_bins.max(16);
    let half_span = if half_span.is_finite() { half_span } else { 0.0 };
    let total = (2.0 * half_span).max(1.0);
    let mut ys = Vec::with_capacity(out_bins);
    for i in 0..out_bins {
        ys.push(-half_span + (i as f64 + 0.5) * (total / out_bins as f64));
    }
    let mut acc = vec![0.0f64; out_bins];
    let mut wsum = vec![0.0f64; out_bins];

    for item in slices {
        let mut psd: Vec<f64> = item
            .psd
            .iter()
            .map(|v| *v as f64 + item.offset_db)
            .collect();
        if psd.len() < 2 {
            continue;
        }
        if flatten {
            let baseline = flatten_baseline(&psd);
            for (v, b) in psd.iter_mut().zip(baseline.iter()) {
                *v -= *b;
            }
            let med = median(&psd);
            if med.is_finite() {
                for v in psd.iter_mut() {
                    *v -= med;
                }
            }
        }
        let span = item.span;
        let usable = if item.usable > 0.0 { item.usable } else { span * 0.90 };
        if !(span > 0.0) {
            continue;
        }
        let x = item.x;
        let full_half = span / 2.0;
        let mut idx_valid: Vec<usize> = Vec::new();
        let mut dv_valid: Vec<f64> = Vec::new();
        for (i, &y) in ys.iter().enumerate() {
            let d = y - x;
            if d.abs() < full_half {
                idx_valid.push(i);
                dv_valid.push(d);
            }
        }
        if idx_valid.is_empty() {
            continue;
        }
        let vals = sample_psd(&psd, span, &dv_valid);
        let margin = ((span - usable) / 2.0).max(1e-9);
        let no_taper = span - usable <= 1e-6;
        for (k, &i) in idx_valid.iter().enumerate() {
            let inside = full_half - dv_valid[k].abs();
            let w = if no_taper {
                if inside > 0.0 { 1.0 } else { 0.0 }
            } else {
                (inside / margin).clamp(0.0, 1.0)
            };
            acc[i] += vals[k] * w;
            wsum[i] += w;
        }
    }

    let mut out = vec![f64::NAN; out_bins];
    let mut good_vals: Vec<f64> = Vec::new();
    for i in 0..out_bins {
        if wsum[i] > 1e-9 {
            out[i] = acc[i] / wsum[i];
            good_vals.push(out[i]);
        }
    }
    if good_vals.len() < out_bins {
        let fill = if good_vals.is_empty() {
            -120.0
        } else {
            median(&good_vals) - 12.0
        };
        for v in out.iter_mut() {
            if v.is_nan() {
                *v = fill;
            }
        }
    }
    let all_med = median(&out);
    let med = if all_med.is_finite() { all_med } else { 0.0 };
    let span_db = SPECTRUM_HI_DB - SPECTRUM_LO_DB;
    out.iter()
        .map(|v| {
            let rel = v - med;
            let scaled = ((rel - SPECTRUM_LO_DB) / span_db) * 255.0;
            scaled.clamp(0.0, 255.0) as u8
        })
        .collect()
}

// ---------------------------------------------------------------------------
// Device rate bounds / choices
// ---------------------------------------------------------------------------
pub fn device_rate_bounds(device: &Arc<dyn SdrDevice>) -> (u32, u32) {
    let info = device.info();
    let driver = info.driver.to_lowercase();
    let max_rate = if info.max_sample_rate > 0 {
        info.max_sample_rate.min(u32::MAX as u64) as u32
    } else {
        3_200_000
    };
    match driver.as_str() {
        "sdrplay" => {
            let hi = 3_200_000u32.min(2_000_000u32.max(max_rate));
            (2_000_000, hi)
        }
        "fobos" => {
            let lo = 8_000_000u32;
            (lo, lo.max(max_rate))
        }
        "hackrf" => {
            let lo = 2_000_000u32;
            let hi = lo.max(20_000_000u32.min(if max_rate > 0 { max_rate } else { 20_000_000 }));
            (lo, hi)
        }
        "b200" => {
            let lo = 1_000_000u32;
            let hi = lo.max(56_000_000u32.min(if max_rate > 0 { max_rate } else { 56_000_000 }));
            (lo, hi)
        }
        "mock" => {
            let lo = 240_000u32;
            let hi = lo.max(50_000_000u32.min(if max_rate > 0 { max_rate } else { 50_000_000 }));
            (lo, hi)
        }
        _ => {
            let hi = 3_200_000u32.min(240_000u32.max(max_rate));
            (240_000, hi)
        }
    }
}

pub fn device_rate_target(device: &Arc<dyn SdrDevice>, desired: Option<f64>) -> u32 {
    let (lo, hi) = device_rate_bounds(device);
    let mut value = match desired {
        Some(v) if v.is_finite() && v > 0.0 => v.round_ties_even() as i64,
        _ => lo as i64,
    };
    value = value.clamp(lo as i64, hi as i64);
    let mut value = value as u32;
    let snapped = device.normalize_sample_rate(value);
    if snapped > 0 {
        value = snapped.clamp(lo, hi);
    }
    value
}

pub fn device_rate_choices(device: &Arc<dyn SdrDevice>, current: u32) -> Vec<u32> {
    let info = device.info();
    let driver = info.driver.to_lowercase();
    let (lo, hi) = device_rate_bounds(device);
    let mut values: Vec<u32> = match driver.as_str() {
        "fobos" => {
            let mut raw = vec![8.0, 10.0, 12.5, 16.0, 20.0, 25.0, 32.0, 40.0, 50.0];
            if hi >= 64_000_000 {
                raw.push(64.0);
            }
            raw.into_iter().map(|r| (r * 1_000_000.0) as u32).collect()
        }
        "sdrplay" => vec![2_000_000, 2_400_000, 3_200_000],
        "hackrf" => [2.0, 4.0, 8.0, 10.0, 12.5, 16.0, 20.0]
            .into_iter()
            .map(|r| (r * 1_000_000.0) as u32)
            .collect(),
        "b200" => [1.0, 2.0, 4.0, 8.0, 12.5, 16.0, 20.0, 25.0, 32.0, 40.0, 50.0, 56.0]
            .into_iter()
            .map(|r| (r * 1_000_000.0) as u32)
            .collect(),
        "mock" => vec![
            240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000,
            4_800_000, 8_000_000, 10_000_000, 16_000_000, 20_000_000, 25_000_000,
            32_000_000, 40_000_000, 50_000_000,
        ],
        _ => vec![1_200_000, 2_000_000, 2_400_000, 3_200_000],
    };
    if current > 0 {
        values.push(current);
    }
    let mut out: Vec<u32> = Vec::new();
    for v in values {
        let target = device_rate_target(device, Some(v as f64));
        if target >= lo && target <= hi && !out.contains(&target) {
            out.push(target);
        }
    }
    out.sort_unstable();
    out
}

// ---------------------------------------------------------------------------
// Slot state / queues
// ---------------------------------------------------------------------------
#[derive(Clone)]
enum QueueItem {
    Chunk(AudioChunk),
    Error(String),
}

pub(crate) struct Slot {
    pub(crate) device: Arc<dyn SdrDevice>,
    pub(crate) st: Mutex<SlotState>,
    io: tokio::sync::Mutex<()>,
    queue: Mutex<VecDeque<QueueItem>>,
    queue_watch: watch::Sender<u64>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

#[derive(Clone)]
pub(crate) struct SlotState {
    pub(crate) role: String,
    pub(crate) usable_hz: f64,
    pub(crate) span_hz: f64,
    pub(crate) x: f64,
    pub(crate) connected: bool,
    pub(crate) error: String,
    pub(crate) target_center: u64,
    pub(crate) target_mode: String,
    pub(crate) physical_offset: f64,
    pub(crate) desired_rate: u32,
    pub(crate) bandwidth_hz: Option<u32>,
    pub(crate) psd_db: Option<Vec<f32>>,
    pub(crate) psd_span_hz: f64,
    pub(crate) psd_time: Option<Instant>,
    pub(crate) level_db: Option<f64>,
    pub(crate) noise_density_db: Option<f64>,
    pub(crate) psd_floor_db: Option<f64>,
}

impl SlotState {
    fn new(role: &str) -> Self {
        Self {
            role: role.to_string(),
            usable_hz: 0.0,
            span_hz: 0.0,
            x: 0.0,
            connected: false,
            error: String::new(),
            target_center: 0,
            target_mode: "nfm".into(),
            physical_offset: 0.0,
            desired_rate: 0,
            bandwidth_hz: None,
            psd_db: None,
            psd_span_hz: 0.0,
            psd_time: None,
            level_db: None,
            noise_density_db: None,
            psd_floor_db: None,
        }
    }
}

impl Slot {
    fn new(device: Arc<dyn SdrDevice>, role: &str) -> Arc<Self> {
        let (tx, _rx) = watch::channel(0u64);
        Arc::new(Self {
            device,
            st: Mutex::new(SlotState::new(role)),
            io: tokio::sync::Mutex::new(()),
            queue: Mutex::new(VecDeque::with_capacity(4)),
            queue_watch: tx,
            worker: Mutex::new(None),
        })
    }

    fn key(&self) -> SlotKey {
        self as *const Slot as usize
    }

    fn name(&self) -> String {
        let info = self.device.info();
        if info.name.is_empty() {
            info.id
        } else {
            info.name
        }
    }

    fn role(&self) -> String {
        self.st.lock().unwrap_or_else(|e| e.into_inner()).role.clone()
    }

    fn connected(&self) -> bool {
        self.st.lock().unwrap_or_else(|e| e.into_inner()).connected
    }

    fn span_hz(&self) -> f64 {
        self.st.lock().unwrap_or_else(|e| e.into_inner()).span_hz
    }

    fn drain_queue(&self) {
        self.queue.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    fn queue_len(&self) -> usize {
        self.queue.lock().unwrap_or_else(|e| e.into_inner()).len()
    }

    fn enqueue(&self, item: QueueItem) {
        {
            let mut q = self.queue.lock().unwrap_or_else(|e| e.into_inner());
            if q.len() >= 4 {
                q.pop_front();
            }
            q.push_back(item);
        }
        let cur = *self.queue_watch.borrow();
        let _ = self.queue_watch.send(cur.wrapping_add(1));
    }
}

async fn queue_pop_timeout(slot: &Arc<Slot>, timeout: Duration) -> Option<QueueItem> {
    let mut rx = slot.queue_watch.subscribe();
    let deadline = Instant::now() + timeout;
    loop {
        if let Some(item) = slot.queue.lock().unwrap_or_else(|e| e.into_inner()).pop_front() {
            return Some(item);
        }
        let now = Instant::now();
        if now >= deadline {
            return None;
        }
        let remain = deadline - now;
        match tokio::time::timeout(remain, rx.changed()).await {
            Ok(Ok(())) => continue,
            Ok(Err(_)) => return None,
            Err(_) => return slot.queue.lock().unwrap_or_else(|e| e.into_inner()).pop_front(),
        }
    }
}

// ---------------------------------------------------------------------------
// Shared multi-device core
// ---------------------------------------------------------------------------
pub(crate) struct Core {
    slots: Mutex<Vec<Arc<Slot>>>,
    info: Mutex<SdrInfo>,
    center: Mutex<u64>,
    mode: Mutex<String>,
    user_offset: Mutex<f64>,
    active: Mutex<Option<Arc<Slot>>>,
    half_span: Mutex<f64>,
    topo_lock: tokio::sync::Mutex<()>,
    opened: AtomicBool,
    closed: AtomicBool,
    preopened: AtomicBool,
    rates_configured: AtomicBool,
    base_sample_rate: AtomicU32,
    level_offsets: Mutex<Option<HashMap<SlotKey, f64>>>,
    gain_db: Mutex<Option<f64>>,
    tune_gen: AtomicU64,
    scanning: AtomicBool,
    scan_spectrum_only: AtomicBool,
    wideband_scan_slots: Mutex<HashSet<SlotKey>>,
    scan_target: Mutex<Option<(u64, String)>>,
    scan_active: Mutex<Option<Arc<Slot>>>,
    extra_scan_slots: Mutex<HashSet<SlotKey>>,
    last_reconn_notify: Mutex<HashMap<SlotKey, Instant>>,
    uvd: crate::uvd::UvdDecoder,
    uvd_last_emit: Mutex<Option<Instant>>,
    uvd_last_total: Mutex<u64>,
    #[allow(dead_code)]
    uvd_publisher: Mutex<Option<Arc<dyn Fn(Value) + Send + Sync>>>,
    iq_cu8_recording: AtomicBool,
    iq_record_slots: Mutex<HashSet<String>>,
    iq_tap_tx: Mutex<Option<tokio::sync::mpsc::Sender<(String, Vec<u8>)>>>,
    iq_tap_rx: Mutex<Option<Arc<tokio::sync::Mutex<tokio::sync::mpsc::Receiver<(String, Vec<u8>)>>>>>,
    spectrum_bins: AtomicUsize,
    spectrum_avg: AtomicU32,
    spectrum_flatten: AtomicBool,
    spectrum_fps: Mutex<String>,
    channel_filter_window: Mutex<String>,
    channel_filter_order: Mutex<i64>,
    filter_audio: AtomicBool,
    bandwidth_hz: Mutex<Option<u32>>,
    last_error: Mutex<String>,
}

struct StitchSnap {
    key: SlotKey,
    x: f64,
    span_hz: f64,
    usable_hz: f64,
    psd: Vec<f32>,
    psd_span_hz: f64,
    psd_floor_db: Option<f64>,
}

fn extract_psd(chunk: &AudioChunk) -> Option<Vec<f32>> {
    if let Some(psd) = chunk.psd_db.as_ref() {
        if psd.len() > 1 {
            return Some(psd.clone());
        }
    }
    if let Some(spec) = chunk.spectrum.as_ref() {
        if chunk.spectrum_bins > 1 && !spec.is_empty() {
            let span = SPECTRUM_HI_DB - SPECTRUM_LO_DB;
            let out: Vec<f32> = spec
                .iter()
                .map(|&b| {
                    let rel = b as f64 / 255.0 * span + SPECTRUM_LO_DB;
                    (rel - 80.0) as f32
                })
                .collect();
            return Some(out);
        }
    }
    None
}

impl Core {
    fn new(devices: Vec<Arc<dyn SdrDevice>>) -> Arc<Self> {
        let cfg = config::global();
        let saved = cfg.receiver_settings();
        let slots: Vec<Arc<Slot>> = devices
            .into_iter()
            .map(|device| {
                let id = device.info().id;
                let role = saved
                    .device_roles
                    .get(&id)
                    .cloned()
                    .filter(|r| matches!(r.as_str(), "both" | "spectrum" | "scan" | "uvd"))
                    .unwrap_or_else(|| "both".into());
                Slot::new(device, &role)
            })
            .collect();
        let gain_db = slots.iter().find_map(|s| s.device.info().gain_db);
        let min_freq = slots
            .iter()
            .map(|s| s.device.info().min_freq)
            .max()
            .unwrap_or(0);
        let max_freq = slots
            .iter()
            .map(|s| {
                let v = s.device.info().max_freq;
                if v == 0 { 9_000_000_000 } else { v }
            })
            .min()
            .unwrap_or(0);
        let init_gain = slots.first().and_then(|s| s.device.info().gain_db);
        let info = SdrInfo {
            id: "multi".into(),
            name: format!("{} SDR", slots.len()),
            driver: "multi".into(),
            min_freq,
            max_freq,
            sample_rate: 0,
            connected: false,
            tuner: String::new(),
            max_sample_rate: 0,
            gain_db: init_gain,
        };
        let core = Arc::new(Self {
            slots: Mutex::new(slots),
            info: Mutex::new(info),
            center: Mutex::new(0),
            mode: Mutex::new("nfm".into()),
            user_offset: Mutex::new(0.0),
            active: Mutex::new(None),
            half_span: Mutex::new(0.0),
            topo_lock: tokio::sync::Mutex::new(()),
            opened: AtomicBool::new(false),
            closed: AtomicBool::new(false),
            preopened: AtomicBool::new(false),
            rates_configured: AtomicBool::new(false),
            base_sample_rate: AtomicU32::new(0),
            level_offsets: Mutex::new(None),
            gain_db: Mutex::new(gain_db),
            tune_gen: AtomicU64::new(0),
            scanning: AtomicBool::new(false),
            scan_spectrum_only: AtomicBool::new(false),
            wideband_scan_slots: Mutex::new(HashSet::new()),
            scan_target: Mutex::new(None),
            scan_active: Mutex::new(None),
            extra_scan_slots: Mutex::new(HashSet::new()),
            last_reconn_notify: Mutex::new(HashMap::new()),
            uvd: crate::uvd::UvdDecoder::new(),
            uvd_last_emit: Mutex::new(None),
            uvd_last_total: Mutex::new(0),
            uvd_publisher: Mutex::new(None),
            iq_cu8_recording: AtomicBool::new(false),
            iq_record_slots: Mutex::new(HashSet::new()),
            iq_tap_tx: Mutex::new(None),
            iq_tap_rx: Mutex::new(None),
            spectrum_bins: AtomicUsize::new(saved.fft.max(16)),
            spectrum_avg: AtomicU32::new(saved.avg.clamp(1, 12) as u32),
            spectrum_flatten: AtomicBool::new(saved.flatten),
            spectrum_fps: Mutex::new(saved.spectrum_fps.clone()),
            channel_filter_window: Mutex::new(saved.filter_window.clone()),
            channel_filter_order: Mutex::new(saved.filter_order),
            filter_audio: AtomicBool::new(saved.filter_audio),
            bandwidth_hz: Mutex::new(None),
            last_error: Mutex::new(String::new()),
        });
        core.layout(true);
        core.update_info();
        core
    }

    fn slot_snapshot(&self) -> Vec<Arc<Slot>> {
        self.slots.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    fn opened(&self) -> bool {
        self.opened.load(Ordering::SeqCst)
    }

    fn scanning(&self) -> bool {
        self.scanning.load(Ordering::SeqCst)
    }

    fn active_slot(&self) -> Option<Arc<Slot>> {
        self.active.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn scan_active_slot(&self) -> Option<Arc<Slot>> {
        self.scan_active.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn extra_scan_contains(&self, key: SlotKey) -> bool {
        self.extra_scan_slots
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .contains(&key)
    }

    fn extra_scan_insert(&self, key: SlotKey) {
        self.extra_scan_slots
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(key);
    }

    fn extra_scan_remove(&self, key: SlotKey) {
        self.extra_scan_slots
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&key);
    }

    fn pano_slots(&self, connected: bool) -> Vec<Arc<Slot>> {
        let slots = self.slot_snapshot();
        let pick = |roles: &[&str]| -> Vec<Arc<Slot>> {
            slots
                .iter()
                .filter(|s| {
                    let st = s.st.lock().unwrap_or_else(|e| e.into_inner());
                    roles.contains(&st.role.as_str()) && (!connected || st.connected)
                })
                .cloned()
                .collect()
        };
        let mut out = pick(&["both", "spectrum"]);
        if out.is_empty() {
            out = pick(&["scan"]);
        }
        out
    }

    fn scan_slots(&self, connected: bool) -> Vec<Arc<Slot>> {
        let slots = self.slot_snapshot();
        let pick = |roles: &[&str]| -> Vec<Arc<Slot>> {
            slots
                .iter()
                .filter(|s| {
                    let st = s.st.lock().unwrap_or_else(|e| e.into_inner());
                    roles.contains(&st.role.as_str()) && (!connected || st.connected)
                })
                .cloned()
                .collect()
        };
        let mut out = pick(&["both", "scan"]);
        if out.is_empty() {
            out = pick(&["spectrum"]);
        }
        out
    }

    fn is_pano_slot(&self, slot: &Arc<Slot>) -> bool {
        self.pano_slots(false).iter().any(|s| Arc::ptr_eq(s, slot))
    }

    fn is_scan_slot(&self, slot: &Arc<Slot>) -> bool {
        self.scan_slots(false).iter().any(|s| Arc::ptr_eq(s, slot))
    }

    fn choose_scan_slot(&self) -> Option<Arc<Slot>> {
        let connected: Vec<Arc<Slot>> = self
            .slot_snapshot()
            .into_iter()
            .filter(|s| s.connected())
            .collect();
        let mut ordered: Vec<Arc<Slot>> = Vec::new();
        for role in ["scan", "both", "spectrum"] {
            for s in &connected {
                if s.role() == role {
                    ordered.push(s.clone());
                }
            }
        }
        if ordered.is_empty() {
            return None;
        }
        let previous = self.scan_active_slot();
        if let Some(prev) = previous.as_ref() {
            if prev.connected() && ordered.iter().any(|s| Arc::ptr_eq(s, prev)) {
                return Some(prev.clone());
            }
            prev.drain_queue();
        }
        Some(ordered[0].clone())
    }

    fn layout(&self, silent: bool) {
        let slots = self.slot_snapshot();
        for slot in &slots {
            let desired = slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate;
            let dev_sr = slot.device.sample_rate();
            let info_sr = slot.device.info().sample_rate as u32;
            let mut span = if desired > 0 {
                desired as f64
            } else if dev_sr > 0 {
                dev_sr as f64
            } else if info_sr > 0 {
                info_sr as f64
            } else {
                0.0
            };
            if span <= 0.0 {
                span = if info_sr > 0 { info_sr as f64 } else { 240_000.0 };
            }
            let frac = usable_fraction(&slot.device.info().driver);
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.span_hz = span;
            st.usable_hz = span * frac;
        }
        let connected = self.pano_slots(true);
        let connected_keys: HashSet<SlotKey> = connected.iter().map(|s| s.key()).collect();
        for slot in &slots {
            if !connected_keys.contains(&slot.key()) {
                slot.st.lock().unwrap_or_else(|e| e.into_inner()).x = 0.0;
            }
        }
        let half = if connected.is_empty() {
            0.0
        } else if connected.len() == 1 {
            let mut st = connected[0].st.lock().unwrap_or_else(|e| e.into_inner());
            st.x = 0.0;
            st.span_hz / 2.0
        } else {
            let widths: Vec<f64> = connected
                .iter()
                .map(|s| s.st.lock().unwrap_or_else(|e| e.into_inner()).usable_hz)
                .collect();
            let (xs, h) = compute_layout(&widths, config::global().multi_overlap_fraction());
            for (slot, x) in connected.iter().zip(xs.into_iter()) {
                slot.st.lock().unwrap_or_else(|e| e.into_inner()).x = x;
            }
            h
        };
        *self.half_span.lock().unwrap_or_else(|e| e.into_inner()) = half;
        if !silent {
            self.update_info();
        }
    }

    fn update_info(&self) {
        let slots = self.slot_snapshot();
        let mut info = self.info.lock().unwrap_or_else(|e| e.into_inner());
        info.connected = false;
        if slots.is_empty() {
            info.id = "multi".into();
            info.driver = "multi".into();
            info.name = "0 SDR".into();
            info.tuner.clear();
            info.sample_rate = 0;
            info.max_sample_rate = 0;
            info.gain_db = None;
            return;
        }
        let n = slots.len();
        let name = format!(
            "{n} SDR: {}",
            slots.iter().map(|s| s.name()).collect::<Vec<_>>().join(" + ")
        );
        let tuner = slots
            .iter()
            .map(|s| {
                let i = s.device.info();
                let t = if !i.tuner.is_empty() { i.tuner } else { i.name };
                if !t.is_empty() { t } else { i.driver }
            })
            .collect::<Vec<_>>()
            .join(" + ");
        let half = *self.half_span.lock().unwrap_or_else(|e| e.into_inner());
        let sr = py_round(2.0 * half).max(0) as u64;
        let gain = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        let connected = slots.iter().any(|s| s.connected());
        info.id = "multi".into();
        info.driver = "multi".into();
        info.name = name;
        info.tuner = tuner;
        info.sample_rate = sr;
        info.max_sample_rate = sr;
        info.gain_db = gain;
        info.connected = connected;
    }

    fn panorama_slices(&self) -> Vec<Value> {
        let pano = self.pano_slots(true);
        if pano.is_empty() {
            return Vec::new();
        }
        let single = pano.len() == 1;
        let center_i = *self.center.lock().unwrap_or_else(|e| e.into_inner()) as i64;
        let center_all = py_round(center_i as f64);
        let half_span = *self.half_span.lock().unwrap_or_else(|e| e.into_inner());
        let stitch_lo = if center_all != 0 && half_span > 0.0 {
            Some(center_all as f64 - half_span)
        } else {
            None
        };
        let stitch_hi = if center_all != 0 && half_span > 0.0 {
            Some(center_all as f64 + half_span)
        } else {
            None
        };
        let level_offsets = self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let mut slices = Vec::new();
        for slot in &pano {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner()).clone();
            let dev_sr = slot.device.sample_rate();
            let info_sr = slot.device.info().sample_rate as u32;
            let span = if st.span_hz > 0.0 {
                st.span_hz
            } else if st.desired_rate > 0 {
                st.desired_rate as f64
            } else if dev_sr > 0 {
                dev_sr as f64
            } else if info_sr > 0 {
                info_sr as f64
            } else {
                0.0
            };
            if span <= 0.0 {
                continue;
            }
            let (mut center, width) = if single {
                let c = if center_all != 0 {
                    center_all
                } else if st.target_center != 0 {
                    py_round(st.target_center as f64)
                } else {
                    0
                };
                (c as f64, span)
            } else {
                (
                    py_round(center_i as f64 + st.x) as f64,
                    if st.usable_hz > 0.0 { st.usable_hz } else { span * 0.90 },
                )
            };
            let half = width / 2.0;
            let mut lo = center - half;
            let mut hi = center + half;
            if let (Some(sl), Some(sh)) = (stitch_lo, stitch_hi) {
                lo = lo.max(sl);
                hi = hi.min(sh);
                center = py_round((lo + hi) / 2.0) as f64;
            }
            if hi <= lo {
                continue;
            }
            let info = slot.device.info();
            let level_db = match &level_offsets {
                Some(map) if !map.is_empty() => {
                    Some(round1(*map.get(&slot.key()).unwrap_or(&0.0)))
                }
                _ => None,
            };
            slices.push(json!({
                "id": info.id,
                "name": slot.name(),
                "driver": info.driver,
                "center_hz": py_round(center),
                "span_hz": py_round(width),
                "lo_hz": py_round(lo),
                "hi_hz": py_round(hi),
                "noise_floor_db": st.psd_floor_db.map(round1),
                "level_offset_db": level_db,
            }));
        }
        slices
    }

    fn span_choices(&self) -> Vec<Value> {
        let connected = self.pano_slots(true);
        if connected.len() < 2 {
            return Vec::new();
        }
        let widths: Vec<f64> = connected
            .iter()
            .map(|s| s.st.lock().unwrap_or_else(|e| e.into_inner()).usable_hz)
            .collect();
        let current = round_to(config::global().multi_overlap_fraction() * 100.0, 2);
        let mut values: Vec<f64> = vec![0.0, 10.0, 25.0, 50.0, current];
        values.sort_by(|a, b| a.total_cmp(b));
        values.dedup_by(|a, b| (*a - *b).abs() < 1e-9);
        let mut out = Vec::new();
        for pct in values {
            if !(0.0..=50.0).contains(&pct) {
                continue;
            }
            let (_, half) = compute_layout(&widths, pct / 100.0);
            out.push(json!({
                "percent": round_to(pct, 2),
                "span_hz": py_round(2.0 * half),
            }));
        }
        out
    }

    fn uvd_snapshot(&self) -> Value {
        let slots = self.slot_snapshot();
        let slot = slots.iter().find(|s| s.role() == "uvd");
        let decoded = self.uvd.snapshot();
        let mut result = json!({
            "selected": slot.is_some(),
            "running": false,
            "status": "Сканер не вибраний",
            "scanner_id": Value::Null,
            "scanner_name": Value::Null,
            "freq_hz": UVD_FREQ_HZ,
            "sample_rate": 0,
            "messages": decoded.get("messages").cloned().unwrap_or_else(|| json!([])),
            "messages_total": decoded.get("messages_total").cloned().unwrap_or_else(|| json!(0)),
            "last_message_ts": decoded.get("last_message_ts").cloned().unwrap_or(Value::Null),
        });
        let Some(slot) = slot else { return result };
        let st = slot.st.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let rate = if st.desired_rate > 0 {
            st.desired_rate
        } else {
            slot.device.sample_rate()
        };
        let info = slot.device.info();
        if let Some(obj) = result.as_object_mut() {
            obj.insert("scanner_id".into(), json!(info.id));
            obj.insert("scanner_name".into(), json!(slot.name()));
            obj.insert("sample_rate".into(), json!(rate));
            if !st.connected {
                obj.insert("status".into(), json!("Сканер не підключений"));
                return result;
            }
            obj.insert("running".into(), json!(true));
            let recent = self.uvd.last_feed_recent(Duration::from_secs(2));
            obj.insert(
                "status".into(),
                json!(if recent { "Декодування 740 МГц" } else { "Очікування IQ на 740 МГц" }),
            );
        }
        result
    }

    fn publish_uvd(&self, force: bool) {
        let Some(callback) = self
            .uvd_publisher
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()
        else {
            return;
        };
        let snap = self.uvd_snapshot();
        let total = snap
            .get("messages_total")
            .and_then(|v| v.as_u64())
            .unwrap_or(0);
        let now = Instant::now();
        {
            let mut last_emit = self
                .uvd_last_emit
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            let mut last_total = self
                .uvd_last_total
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            if !force {
                if total == *last_total
                    && last_emit
                        .map(|t| now.duration_since(t) < Duration::from_secs(1))
                        .unwrap_or(false)
                {
                    return;
                }
                if last_emit
                    .map(|t| now.duration_since(t) < Duration::from_millis(200))
                    .unwrap_or(false)
                {
                    return;
                }
            }
            *last_emit = Some(now);
            *last_total = total;
        }
        let payload = json!({"type": "uvd", "uvd": snap});
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| callback(payload)));
    }

    fn iq_capable(&self) -> bool {
        !self.iq_record_devices().is_empty()
    }

    fn gain_max_db(&self) -> f64 {
        let slots = self.slot_snapshot();
        let connected: Vec<Arc<Slot>> = slots.iter().filter(|s| s.connected()).cloned().collect();
        let targets = if connected.is_empty() { slots } else { connected };
        let mut best: Option<f64> = None;
        for slot in targets {
            let value = slot.device.gain_max_db();
            if value.is_finite() && value > 0.0 {
                best = Some(best.map(|b| b.min(value)).unwrap_or(value));
            }
        }
        best.unwrap_or(50.0)
    }

    fn iq_record_devices(&self) -> Vec<Value> {
        let drivers = ["rtltcp", "rtlsdr", "sdrplay", "fobos", "hackrf", "b200"];
        let mut out = Vec::new();
        let active = self.active_slot();
        for slot in self.pano_slots(true) {
            let info = slot.device.info();
            let driver = info.driver.to_lowercase();
            if !drivers.contains(&driver.as_str()) {
                continue;
            }
            let (rate, center) = {
                let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                let dev_rate = slot.device.sample_rate();
                let rate = if dev_rate > 0 {
                    dev_rate
                } else if st.desired_rate > 0 {
                    st.desired_rate
                } else {
                    info.sample_rate as u32
                };
                (rate, st.target_center as f64)
            };
            let is_active = active
                .as_ref()
                .map(|a| Arc::ptr_eq(a, &slot))
                .unwrap_or(false);
            out.push(json!({
                "id": info.id,
                "name": slot.name(),
                "driver": driver,
                "sample_rate": rate as f64,
                "center_hz": center,
                "active": is_active,
            }));
        }
        out
    }

    fn iq_tap_matches(&self, slot: &Arc<Slot>) -> bool {
        if !self.iq_cu8_recording.load(Ordering::SeqCst) {
            return false;
        }
        let selected = self
            .iq_record_slots
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        selected.is_empty() || selected.contains(&slot.device.info().id)
    }

    fn apply_iq_selection(&self, enabled: bool, ids: Vec<String>) {
        self.iq_cu8_recording.store(enabled, Ordering::SeqCst);
        let selected: HashSet<String> = if enabled {
            ids.into_iter().filter(|s| !s.trim().is_empty()).collect()
        } else {
            HashSet::new()
        };
        *self
            .iq_record_slots
            .lock()
            .unwrap_or_else(|e| e.into_inner()) = selected.clone();
        if enabled {
            let (tx, rx) = tokio::sync::mpsc::channel(256);
            *self.iq_tap_tx.lock().unwrap_or_else(|e| e.into_inner()) = Some(tx);
            *self.iq_tap_rx.lock().unwrap_or_else(|e| e.into_inner()) =
                Some(Arc::new(tokio::sync::Mutex::new(rx)));
        } else {
            *self.iq_tap_tx.lock().unwrap_or_else(|e| e.into_inner()) = None;
            *self.iq_tap_rx.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
        for slot in self.slot_snapshot() {
            let id = slot.device.info().id;
            let matches = selected.is_empty() || selected.contains(&id);
            let want = slot.role() == "uvd" || (enabled && matches);
            slot.device.set_iq_recording_enabled(want);
        }
    }

    fn set_iq_recording_selected(&self, enabled: bool, device_id: Option<&str>) {
        let ids = if enabled {
            device_id.map(|s| vec![s.to_string()]).unwrap_or_default()
        } else {
            Vec::new()
        };
        self.apply_iq_selection(enabled, ids);
    }

    fn set_iq_recording_selected_many(&self, enabled: bool, device_ids: &[String]) {
        self.apply_iq_selection(enabled, device_ids.to_vec());
    }

    fn tap_iq(&self, device_id: &str, raw: &[u8]) {
        if raw.is_empty() {
            return;
        }
        let tx = self
            .iq_tap_tx
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        if let Some(tx) = tx {
            if tx.try_send((device_id.to_string(), raw.to_vec())).is_err() {
                // The writer/queue is backed up; this is rare after moving
                // disk I/O to a dedicated thread. Log only the first drop.
                static DROPS: AtomicU64 = AtomicU64::new(0);
                let drops = DROPS.fetch_add(1, Ordering::Relaxed) + 1;
                if drops == 1 || drops % 100 == 0 {
                    eprintln!("[iq] tap queue full: dropped {} chunk(s)", drops);
                }
            }
        }
    }

    async fn iq_tap_tagged_chunk(&self) -> Option<(String, Vec<u8>)> {
        let rx = self
            .iq_tap_rx
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()?;
        let mut guard = rx.lock().await;
        guard.recv().await
    }

    fn try_iq_tap_chunk(&self) -> Option<(String, Vec<u8>)> {
        let rx = self
            .iq_tap_rx
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone()?;
        let mut guard = rx.try_lock().ok()?;
        guard.try_recv().ok()
    }

    async fn iq_tap_chunk(&self) -> Option<Vec<u8>> {
        self.iq_tap_tagged_chunk().await.map(|(_, raw)| raw)
    }

    fn sample_rate_limit(&self) -> u32 {
        let mut total: u64 = 0;
        for slot in self.pano_slots(true) {
            let (_, hi) = device_rate_bounds(&slot.device);
            total += hi as u64;
        }
        if total > 0 {
            return total.min(u32::MAX as u64) as u32;
        }
        let info = self.info.lock().unwrap_or_else(|e| e.into_inner());
        let v = info.max_sample_rate;
        if v > 0 { v.min(u32::MAX as u64) as u32 } else { 3_200_000 }
    }

    fn base_sample_rate(&self) -> u32 {
        let base = self.base_sample_rate.load(Ordering::SeqCst);
        if base > 0 {
            base
        } else {
            self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate as u32
        }
    }

    // -- lifecycle ---------------------------------------------------------
    async fn open_one(&self, slot: &Arc<Slot>) -> bool {
        let previous_error = slot.st.lock().unwrap_or_else(|e| e.into_inner()).error.clone();
        let already = slot.connected();
        if !already {
            self.apply_preopen_rate(slot, None).await;
            let res = tokio::time::timeout(Duration::from_secs(35), slot.device.open()).await;
            match res {
                Ok(Ok(())) => {}
                Ok(Err(msg)) => {
                    {
                        let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                        st.connected = false;
                        st.error = msg.clone();
                    }
                    let _ = slot.device.close().await;
                    if msg != previous_error {
                        eprintln!("[multi] cannot open {}: {msg}", slot.name());
                    }
                    return false;
                }
                Err(_) => {
                    let msg = "open timeout".to_string();
                    {
                        let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                        st.connected = false;
                        st.error = msg.clone();
                    }
                    let _ = slot.device.close().await;
                    if msg != previous_error {
                        eprintln!("[multi] cannot open {}: {msg}", slot.name());
                    }
                    return false;
                }
            }
        }
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.connected = true;
            st.error.clear();
        }
        true
    }

    async fn open(self: &Arc<Self>) -> Result<(), String> {
        if self.opened() {
            return Ok(());
        }
        self.closed.store(false, Ordering::SeqCst);
        let preopened = self.preopened.swap(false, Ordering::SeqCst);
        let slots = self.slot_snapshot();
        if !preopened {
            let futs = slots.iter().map(|s| self.open_one(s));
            let results = futures_util::future::join_all(futs).await;
            if !results.iter().any(|ok| *ok) {
                return Err("no SDR devices could be opened yet".into());
            }
        } else {
            for slot in &slots {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.connected = true;
                st.error.clear();
            }
        }

        for slot in &slots {
            {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.psd_db = None;
                st.psd_span_hz = 0.0;
                st.psd_time = None;
            }
            slot.drain_queue();
        }

        self.apply_initial_rates().await;
        self.apply_saved_gains().await;
        self.layout(false);
        self.apply_receiver_settings().await;
        self.opened.store(true, Ordering::SeqCst);
        self.tune_gen.fetch_add(1, Ordering::SeqCst);
        {
            let mut center = self.center.lock().unwrap_or_else(|e| e.into_inner());
            if *center == 0 {
                *center = 100_000_000;
            }
        }
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        let mode = self.mode.lock().unwrap_or_else(|e| e.into_inner()).clone();
        for slot in &slots {
            if self.is_pano_slot(slot) {
                let x = slot.st.lock().unwrap_or_else(|e| e.into_inner()).x;
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.target_center = py_round(center as f64 + x).max(0) as u64;
                st.physical_offset = 0.0;
                st.target_mode = mode.clone();
            } else if slot.role() == "uvd" {
                {
                    let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                    st.target_center = UVD_FREQ_HZ;
                    st.target_mode = "nfm".into();
                    st.physical_offset = 0.0;
                }
                self.set_uvd_iq(slot, true);
                self.tune_device_slot(slot, UVD_FREQ_HZ, "nfm", 0.0).await;
                slot.drain_queue();
            } else {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                if st.target_center == 0 {
                    st.target_center = center;
                }
                st.target_mode = mode.clone();
            }
            let mut w = slot.worker.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(old) = w.take() {
                old.abort();
            }
            *w = Some(tokio::spawn(pump(self.clone(), slot.clone())));
        }
        eprintln!(
            "[multi] multi-SDR ready: {} | span {:.3} MHz | roles {}",
            self.info().name,
            self.info().sample_rate as f64 / 1e6,
            slots
                .iter()
                .map(|s| format!("{}={}", s.device.info().id, s.role()))
                .collect::<Vec<_>>()
                .join(", ")
        );
        Ok(())
    }

    fn info(&self) -> SdrInfo {
        self.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn apply_preopen_rate_sync(&self, slot: &Arc<Slot>) -> u32 {
        if slot.role() == "uvd" {
            return device_rate_target(&slot.device, Some(UVD_NOMINAL_RATE));
        }
        let saved = config::global().receiver_settings();
        let desired = saved.sample_rate;
        let id = slot.device.info().id;
        let current = slot.device.sample_rate();
        let current = if current > 0 {
            current
        } else {
            let v = slot.device.info().sample_rate as u32;
            if v > 0 { v } else { 240_000 }
        };
        let saved_rate = saved.device_rates.get(&id).copied().unwrap_or(0);
        let driver = slot.device.info().driver.to_lowercase();
        let target = if saved_rate > 0 {
            saved_rate
        } else if (driver == "hackrf" || driver == "b200" || driver == "mock") && desired == 2_400_000 && current >= 8_000_000 {
            current
        } else if desired >= 240_000 {
            desired
        } else {
            current
        };
        device_rate_target(&slot.device, Some(target as f64))
    }

    async fn apply_preopen_rate(&self, slot: &Arc<Slot>, target: Option<u32>) {
        if slot.device.info().driver.to_lowercase() != "fobos" {
            return;
        }
        let rate = match target {
            Some(t) if t > 0 => t,
            _ => {
                let d = slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate;
                if d > 0 {
                    d
                } else {
                    self.apply_preopen_rate_sync(slot)
                }
            }
        };
        if rate == 0 {
            return;
        }
        let _ = slot.device.set_sample_rate(rate).await;
    }

    async fn apply_initial_rates(&self) {
        if self.rates_configured.swap(true, Ordering::SeqCst) {
            return;
        }
        let saved = config::global().receiver_settings();
        let desired = saved.sample_rate;
        let overrides = saved.device_rates.clone();
        let slots = self.slot_snapshot();
        let mut rates: Vec<u32> = Vec::new();
        let mut pano_rates: Vec<u32> = Vec::new();
        for slot in &slots {
            let info = slot.device.info();
            let mut current = slot.device.sample_rate();
            if current == 0 {
                let v = info.sample_rate as u32;
                current = if v > 0 { v } else { 240_000 };
            }
            let slot_id = info.id.clone();
            let saved_rate = overrides.get(&slot_id).copied().unwrap_or(0);
            let driver = info.driver.to_lowercase();
            let role = slot.role();
            let raw_target = if role == "uvd" {
                UVD_NOMINAL_RATE
            } else if saved_rate > 0 {
                saved_rate as f64
            } else if (driver == "hackrf" || driver == "b200" || driver == "mock") && desired == 2_400_000 && current >= 8_000_000 {
                current as f64
            } else if desired >= 240_000 {
                desired as f64
            } else {
                current as f64
            };
            let target = device_rate_target(&slot.device, Some(raw_target));
            let connected = slot.connected();
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate = target;
            if connected && target != current {
                match slot.device.set_sample_rate(target).await {
                    true => {}
                    false => eprintln!("[multi] {} rejected sample rate {target}", slot.name()),
                }
            }
            rates.push(target);
            if role == "both" || role == "spectrum" {
                pano_rates.push(target);
            }
        }
        let chosen = if !pano_rates.is_empty() { pano_rates } else { rates };
        let base = if chosen.is_empty() {
            0
        } else {
            py_round(chosen.iter().map(|v| *v as f64).sum::<f64>() / chosen.len() as f64).max(0) as u32
        };
        self.base_sample_rate.store(base, Ordering::SeqCst);
        self.layout(false);
        self.update_info();
    }

    async fn apply_saved_gain(&self, slot: &Arc<Slot>) -> bool {
        let settings = config::global().receiver_settings();
        let saved_gains = settings.device_gains;
        let slot_id = slot.device.info().id;
        let mut applied = false;
        if let Some(value) = saved_gains.get(&slot_id).copied() {
            if slot.device.set_gain(value).await {
                applied = true;
                if let Some(numeric) = value {
                    let mut g = self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
                    match *g {
                        None => *g = Some(numeric),
                        Some(cur) if (cur - numeric).abs() > 0.01 => *g = None,
                        _ => {}
                    }
                    let gain = *g;
                    drop(g);
                    self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = gain;
                }
            }
        }
        if let Some(serde_json::Value::Object(profile)) = settings.device_gain_profiles.get(&slot_id) {
            let parse_num = |v: Option<&serde_json::Value>| -> Option<f64> {
                let v = v?;
                v.as_f64().or_else(|| {
                    v.as_str()
                        .and_then(|s| s.trim().replace(',', ".").parse::<f64>().ok())
                })
            };
            let lna = parse_num(profile.get("lna").or_else(|| profile.get("lna_db")));
            let vga = parse_num(profile.get("vga").or_else(|| profile.get("vga_db")));
            let amp = profile
                .get("amp")
                .or_else(|| profile.get("amp_enabled"))
                .and_then(|v| v.as_bool());
            if lna.is_some() || vga.is_some() || amp.is_some() {
                if slot.device.set_gain_profile(lna, vga, amp).await {
                    applied = true;
                }
            }
        }
        applied
    }

    async fn apply_saved_options(&self, slot: &Arc<Slot>) -> bool {
        let settings = config::global().receiver_settings();
        let slot_id = slot.device.info().id;
        let Some(Value::Object(entry)) = settings.device_options.get(&slot_id) else {
            return false;
        };
        let mut applied = false;
        for (key, value) in entry {
            if slot.device.set_hardware_option(key, value).await {
                applied = true;
            }
        }
        applied
    }

    async fn set_device_option(
        &self,
        dev_id: Option<&str>,
        key: &str,
        value: &Value,
    ) -> bool {
        if self.closed() {
            return false;
        }
        let name = key.trim();
        if name.is_empty() {
            return false;
        }
        let target = dev_id.unwrap_or("").trim().to_string();
        let slots = self.slot_snapshot();
        let selected: Vec<Arc<Slot>> = if target.is_empty() {
            slots
        } else {
            slots
                .into_iter()
                .filter(|s| s.device.info().id == target)
                .collect()
        };
        if selected.is_empty() {
            return false;
        }
        let option_keys = [
            "baseband_filter_hz",
            "bias_tee",
            "ppm",
            "offset_tuning",
            "direct_sampling",
            "digital_agc",
            "antenna",
            "wire_format",
            "num_recv_frames",
            "recv_frame_size",
            "master_clock_rate",
            "clock_source",
            "time_source",
        ];
        let mut ok = false;
        let mut saved = config::global().receiver_settings().device_options;
        let mut changed = false;
        for slot in selected {
            let res = {
                let _io = slot.io.lock().await;
                slot.device.set_hardware_option(name, value).await
            };
            if res {
                ok = true;
                if let Some(Value::Object(hw)) = slot.device.hardware_options() {
                    let slot_id = slot.device.info().id;
                    let mut entry = saved
                        .get(&slot_id)
                        .and_then(|v| v.as_object())
                        .cloned()
                        .unwrap_or_default();
                    for opt_key in option_keys {
                        if let Some(v) = hw.get(opt_key) {
                            entry.insert(opt_key.to_string(), v.clone());
                        }
                    }
                    saved.insert(slot_id, Value::Object(entry));
                    changed = true;
                }
            }
        }
        if changed {
            let mut patch = Map::new();
            patch.insert(
                "device_options".into(),
                serde_json::to_value(&saved).unwrap_or(json!({})),
            );
            config::global().save_receiver_settings(&patch);
        }
        if ok && matches!(name, "baseband_filter_hz" | "ppm" | "direct_sampling") {
            *self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
        ok
    }

    async fn set_device_gain_profile(
        &self,
        dev_id: Option<&str>,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        if self.closed() {
            return false;
        }
        let target = dev_id.unwrap_or("").trim().to_string();
        let slots = self.slot_snapshot();
        let selected: Vec<Arc<Slot>> = if target.is_empty() {
            slots
        } else {
            slots
                .into_iter()
                .filter(|s| s.device.info().id == target)
                .collect()
        };
        if selected.is_empty() {
            return false;
        }
        let mut ok = false;
        let mut saved = config::global().receiver_settings().device_gain_profiles;
        let mut changed = false;
        for slot in selected {
            let res = {
                let _io = slot.io.lock().await;
                slot.device.set_gain_profile(lna_db, vga_db, amp).await
            };
            if res {
                ok = true;
                if let Some(gp) = slot.device.gain_profile() {
                    saved.insert(
                        slot.device.info().id,
                        json!({
                            "lna": gp.lna_db,
                            "vga": gp.vga_db,
                            "amp": gp.amp,
                        }),
                    );
                    changed = true;
                }
            }
        }
        if changed {
            let mut patch = Map::new();
            patch.insert(
                "device_gain_profiles".into(),
                serde_json::to_value(&saved).unwrap_or(json!({})),
            );
            config::global().save_receiver_settings(&patch);
        }
        if ok {
            *self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
        ok
    }

    async fn apply_saved_gains(&self) {
        for slot in self.slot_snapshot() {
            if slot.connected() {
                self.apply_saved_gain(&slot).await;
                self.apply_saved_options(&slot).await;
            }
        }
        let gain = *self.gain_db.lock().unwrap_or_else(|e| e.into_inner());
        self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = gain;
    }

    async fn apply_receiver_settings(&self) {
        let bins = self.spectrum_bins.load(Ordering::SeqCst);
        let avg = self.spectrum_avg.load(Ordering::SeqCst);
        let flatten = self.spectrum_flatten.load(Ordering::SeqCst);
        let bw = *self.bandwidth_hz.lock().unwrap_or_else(|e| e.into_inner());
        for slot in self.slot_snapshot() {
            if !slot.connected() {
                continue;
            }
            slot.device.set_spectrum_bins(bins);
            slot.device.set_waterfall_config(Some(avg), Some(flatten));
            if bw.is_some() {
                slot.device.set_bandwidth(bw);
            }
        }
    }

    async fn apply_preopen_rate_and_open(&self, slot: &Arc<Slot>) -> Result<(), String> {
        if slot.role() == "uvd" {
            self.set_uvd_iq(slot, true);
        }
        let res = tokio::time::timeout(Duration::from_secs(35), slot.device.open()).await;
        match res {
            Ok(Ok(())) => Ok(()),
            Ok(Err(e)) => Err(e),
            Err(_) => Err("open timeout".into()),
        }
    }

    async fn add_device(self: &Arc<Self>, device: Arc<dyn SdrDevice>, sample_rate: Option<u32>) -> bool {
        let slots = self.slot_snapshot();
        if self.closed() && !slots.is_empty() {
            return false;
        }
        let dev_id = device.info().id;
        if slots.iter().any(|s| s.device.info().id == dev_id) {
            return false;
        }
        let saved_cfg = config::global().receiver_settings();
        let role = saved_cfg
            .device_roles
            .get(&dev_id)
            .cloned()
            .filter(|r| matches!(r.as_str(), "both" | "spectrum" | "scan" | "uvd"))
            .unwrap_or_else(|| "both".into());
        let slot = Slot::new(device.clone(), &role);
        let saved = sample_rate
            .filter(|v| *v > 0)
            .or_else(|| saved_cfg.device_rates.get(&dev_id).copied())
            .or_else(|| {
                let b = self.base_sample_rate.load(Ordering::SeqCst);
                if b > 0 { Some(b) } else { None }
            })
            .or_else(|| if saved_cfg.sample_rate > 0 { Some(saved_cfg.sample_rate) } else { None })
            .unwrap_or(2_400_000);
        let target = device_rate_target(&device, Some(saved as f64));
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.desired_rate = target;
            let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
            st.target_center = if center > 0 { center } else { 100_000_000 };
            st.target_mode = self.mode.lock().unwrap_or_else(|e| e.into_inner()).clone();
        }
        let fps = self.spectrum_fps.lock().unwrap_or_else(|e| e.into_inner()).clone();
        device.set_spectrum_fps(&fps);
        let window = self.channel_filter_window.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let order = *self.channel_filter_order.lock().unwrap_or_else(|e| e.into_inner());
        let audio = self.filter_audio.load(Ordering::SeqCst);
        device.set_channel_filter(Some(&window), Some(order), Some(audio));
        {
            let mut list = self.slots.lock().unwrap_or_else(|e| e.into_inner());
            // Re-check under the lock: another slot's id may have changed
            // (waiting placeholder -> real serial) while this slot was built.
            if list.iter().any(|s| s.device.info().id == dev_id) {
                return false;
            }
            list.push(slot.clone());
        }
        self.layout(false);
        if !self.opened() {
            return true;
        }
        let mut w = slot.worker.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(old) = w.take() {
            old.abort();
        }
        *w = Some(tokio::spawn(pump(self.clone(), slot.clone())));
        eprintln!(
            "[multi] hot-added {} (role={}, waiting for connection)",
            slot.name(),
            role
        );
        true
    }

    async fn remove_device(&self, dev_id: &str) -> bool {
        if self.closed() {
            return false;
        }
        let slots = self.slot_snapshot();
        let Some(slot) = slots.iter().find(|s| s.device.info().id == dev_id).cloned() else {
            return false;
        };
        let worker_opt = {
            slot.worker.lock().unwrap_or_else(|e| e.into_inner()).take()
        };
        if let Some(worker) = worker_opt {
            worker.abort();
            let _ = worker.await;
        }
        {
            let mut list = self.slots.lock().unwrap_or_else(|e| e.into_inner());
            list.retain(|s| !Arc::ptr_eq(s, &slot));
        }
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.connected = false;
            st.psd_db = None;
            st.psd_time = None;
        }
        slot.drain_queue();
        {
            let _guard = slot.io.lock().await;
            let _ = slot.device.close().await;
        }
        {
            let mut active = self.active.lock().unwrap_or_else(|e| e.into_inner());
            if active.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false) {
                *active = None;
            }
        }
        {
            let mut sa = self.scan_active.lock().unwrap_or_else(|e| e.into_inner());
            if sa.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false) {
                *sa = None;
            }
        }
        if let Some(map) = self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
            map.remove(&slot.key());
        }
        self.layout(false);
        self.update_info();
        eprintln!("[multi] removed {}", slot.name());
        if self.opened() {
            self.on_topology_change().await;
        }
        true
    }

    async fn close(&self) {
        self.closed.store(true, Ordering::SeqCst);
        self.opened.store(false, Ordering::SeqCst);
        let slots = self.slot_snapshot();
        let mut workers = Vec::new();
        for slot in &slots {
            if let Some(w) = slot.worker.lock().unwrap_or_else(|e| e.into_inner()).take() {
                workers.push(w);
            }
        }
        for w in &workers {
            w.abort();
        }
        for w in workers {
            let _ = w.await;
        }
        for slot in &slots {
            {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.connected = false;
                st.psd_db = None;
                st.psd_time = None;
            }
            slot.drain_queue();
            let _ = slot.device.close().await;
        }
        *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
        *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = None;
        self.scanning.store(false, Ordering::SeqCst);
        self.extra_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clear();
        self.update_info();
    }

    // -- compute mode / pump ----------------------------------------------
    fn slot_compute_mode(&self, slot: &Arc<Slot>) -> &'static str {
        if !slot.connected() {
            return "skip";
        }
        let key = slot.key();
        if self.scanning() && self.wideband_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).contains(&key) {
            return "spectrum";
        }
        let is_scan_target = self
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, slot))
            .unwrap_or(false)
            || self.extra_scan_contains(key);
        if self.scan_spectrum_only.load(Ordering::SeqCst) && self.scanning() && is_scan_target {
            return "spectrum";
        }
        if self.scanning() && is_scan_target {
            return "full";
        }
        let pano = self.pano_slots(true);
        if pano.iter().any(|s| Arc::ptr_eq(s, slot)) {
            let is_active = self.active_slot().map(|s| Arc::ptr_eq(&s, slot)).unwrap_or(false);
            return if is_active { "full" } else { "spectrum" };
        }
        "skip"
    }

    fn set_uvd_iq(&self, slot: &Arc<Slot>, enabled: bool) {
        slot.device.set_iq_recording_enabled(enabled);
    }

    async fn on_slot_connected(&self, slot: &Arc<Slot>) {
        let slot_id = slot.role();
        let _ = slot_id;
        // Recompute panorama width and retune all connected receivers.
        self.on_topology_change().await;
    }

    // -- tuning -------------------------------------------------------------
    async fn tune_device_slot(&self, slot: &Arc<Slot>, center: u64, mode: &str, offset: f64) {
        if !slot.connected() {
            return;
        }
        let guard = match tokio::time::timeout(Duration::from_millis(500), slot.io.lock()).await {
            Ok(g) => g,
            Err(_) => return,
        };
        let res: Result<(), String> = async {
            slot.device.tune(center, mode).await?;
            slot.device.set_offset(offset.round_ties_even() as i64);
            let _ = slot.device.drain().await;
            Ok(())
        }
        .await;
        if let Err(msg) = res {
            {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.connected = false;
                st.error = msg.clone();
            }
            let _ = slot.device.close().await;
            eprintln!("[multi] tune of {} failed: {msg}", slot.name());
            slot.device.notify_failure();
        }
        drop(guard);
    }

    async fn tune_slot(&self, slot: &Arc<Slot>) {
        let (center, mode) = {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            (st.target_center, st.target_mode.clone())
        };
        self.tune_device_slot(slot, center, &mode, 0.0).await;
    }

    async fn retune_scan_locked(&self) {
        if !self.scanning() {
            return;
        }
        let slot = self.choose_scan_slot();
        *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = slot.clone();
        let Some(slot) = slot else { return };
        if !slot.connected() {
            return;
        }
        let target = self.scan_target.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let Some((center, mode)) = target else { return };
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.target_center = center;
            st.target_mode = if mode.is_empty() { "nfm".into() } else { mode.clone() };
            st.physical_offset = 0.0;
        }
        self.tune_gen.fetch_add(1, Ordering::SeqCst);
        self.tune_device_slot(&slot, center, &mode, 0.0).await;
        slot.drain_queue();
    }

    fn set_scan_spectrum_only(&self, active: bool) {
        self.scan_spectrum_only.store(active, Ordering::SeqCst);
    }

    fn wideband_slot_entries(&self) -> Vec<WidebandSlotEntry> {
        let active = self.scan_active_slot();
        self.slot_snapshot()
            .iter()
            .enumerate()
            .map(|(order, slot)| WidebandSlotEntry {
                source: slot.device.clone(),
                slot_key: Some(slot.key()),
                active: active
                    .as_ref()
                    .map(|a| Arc::ptr_eq(a, slot))
                    .unwrap_or(false),
                connected: slot.connected(),
                role: slot.role(),
                order,
            })
            .collect()
    }

    fn wideband_slot_view(self: &Arc<Self>, key: usize) -> Option<Arc<dyn SdrDevice>> {
        let slot = self
            .slot_snapshot()
            .into_iter()
            .find(|slot| slot.key() == key)?;
        Some(Arc::new(MultiScanSlotView {
            core: self.clone(),
            slot,
        }))
    }

    fn set_wideband_scan_slot(&self, slot: &Arc<Slot>, active: bool) {
        let key = slot.key();
        let mut set = self.wideband_scan_slots.lock().unwrap_or_else(|e| e.into_inner());
        if active && self.scanning() && slot.connected() {
            set.insert(key);
        } else {
            set.remove(&key);
        }
    }

    fn set_scanning(&self, active: bool) {
        if active == self.scanning() {
            return;
        }
        self.wideband_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clear();
        self.scanning.store(active, Ordering::SeqCst);
        if active {
            self.extra_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clear();
            let pano = self.pano_slots(true);
            let mut active_slot = self.active_slot();
            if let Some(a) = active_slot.as_ref() {
                if !a.connected() || !pano.iter().any(|s| Arc::ptr_eq(s, a)) {
                    active_slot = None;
                }
            }
            if active_slot.is_none() {
                let off = *self.user_offset.lock().unwrap_or_else(|e| e.into_inner());
                let chosen = self.choose_slot(off);
                active_slot = chosen.filter(|c| pano.iter().any(|s| Arc::ptr_eq(s, c)));
            }
            if let Some(a) = active_slot.as_ref() {
                a.drain_queue();
            }
            *self.active.lock().unwrap_or_else(|e| e.into_inner()) = active_slot;
            let scan_slot = self.choose_scan_slot();
            if let Some(s) = scan_slot.as_ref() {
                s.drain_queue();
            }
            *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = scan_slot;
        } else {
            let slots = self.slot_snapshot();
            let extras = self.extra_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clone();
            for s in &slots {
                if extras.contains(&s.key()) {
                    s.drain_queue();
                }
            }
            self.extra_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clear();
            if let Some(sa) = self.scan_active_slot() {
                sa.drain_queue();
            }
            *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
    }

    fn choose_slot(&self, offset: f64) -> Option<Arc<Slot>> {
        let pano = self.pano_slots(true);
        let mut best: Option<Arc<Slot>> = None;
        let mut best_dist = f64::INFINITY;
        for slot in &pano {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            let dist = (offset - st.x).abs();
            if dist <= st.usable_hz / 2.0 + 1e-6 && dist < best_dist {
                best = Some(slot.clone());
                best_dist = dist;
            }
        }
        if best.is_some() {
            return best;
        }
        for slot in &pano {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            let dist = (offset - st.x).abs();
            if dist < best_dist {
                best = Some(slot.clone());
                best_dist = dist;
            }
        }
        best
    }

    async fn retune_locked(&self) {
        let connected = self.pano_slots(true);
        if connected.is_empty() {
            *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
            *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = 0.0;
            self.update_info();
            return;
        }
        self.tune_gen.fetch_add(1, Ordering::SeqCst);
        let gen = self.tune_gen.load(Ordering::SeqCst);
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        let mode = self.mode.lock().unwrap_or_else(|e| e.into_inner()).clone();
        for slot in &connected {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            if center != 0 {
                st.target_center = py_round(center as f64 + st.x).max(0) as u64;
            }
            st.target_mode = if mode.is_empty() { "nfm".into() } else { mode.clone() };
            st.physical_offset = 0.0;
        }
        let futs = connected.iter().map(|s| self.tune_slot(s));
        futures_util::future::join_all(futs).await;
        if gen != self.tune_gen.load(Ordering::SeqCst) {
            return;
        }
        if self.pano_slots(true).is_empty() {
            self.layout(false);
            *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
            *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = 0.0;
            return;
        }
        if self.pano_slots(true).len() != connected.len() {
            self.layout(false);
        }
        for slot in &connected {
            slot.drain_queue();
        }
        *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
        let sr = self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate as f64;
        let limit = if sr > 0.0 { (sr * 0.47).max(1.0) } else { 0.0 };
        let mut offset = *self.user_offset.lock().unwrap_or_else(|e| e.into_inner());
        offset = if limit > 0.0 { offset.clamp(-limit, limit) } else { 0.0 };
        *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = offset;
        if let Some(selected) = self.choose_slot(offset) {
            let x = selected.st.lock().unwrap_or_else(|e| e.into_inner()).x;
            let phys = offset - x;
            selected.st.lock().unwrap_or_else(|e| e.into_inner()).physical_offset = phys;
            selected.device.set_offset(phys.round_ties_even() as i64);
            *self.active.lock().unwrap_or_else(|e| e.into_inner()) = Some(selected.clone());
            selected.drain_queue();
        }
    }

    async fn on_topology_change(&self) {
        if self.closed() || !self.opened() {
            return;
        }
        let _guard = self.topo_lock.lock().await;
        if self.closed() || !self.opened() {
            return;
        }
        self.layout(false);
        if self.scanning() {
            let scan_bad = self
                .scan_active_slot()
                .map(|s| !s.connected())
                .unwrap_or(false);
            if scan_bad {
                *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = None;
            }
            self.retune_scan_locked().await;
        }
        if self.pano_slots(true).is_empty() {
            *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
            *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = 0.0;
            if !self.scanning() {
                self.tune_gen.fetch_add(1, Ordering::SeqCst);
            }
            for s in self.slot_snapshot() {
                s.drain_queue();
            }
            self.update_info();
            return;
        }
        self.retune_locked().await;
    }

    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        if !self.opened() {
            return Err("multi device is not open".into());
        }
        let _guard = self.topo_lock.lock().await;
        if !self.opened() {
            return Err("multi device is not open".into());
        }
        if self.scanning() {
            *self.scan_target.lock().unwrap_or_else(|e| e.into_inner()) =
                Some((freq, if mode.is_empty() { "nfm".into() } else { mode.to_string() }));
            self.retune_scan_locked().await;
            return Ok(());
        }
        *self.center.lock().unwrap_or_else(|e| e.into_inner()) = freq;
        *self.mode.lock().unwrap_or_else(|e| e.into_inner()) =
            if mode.is_empty() { "nfm".into() } else { mode.to_string() };
        *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = 0.0;
        self.layout(false);
        self.retune_locked().await;
        Ok(())
    }

    fn set_offset(&self, hz: f64) -> bool {
        if !hz.is_finite() {
            return false;
        }
        if self.scanning() {
            let slot = match self.scan_active_slot() {
                Some(s) => Some(s),
                None => self.choose_scan_slot(),
            };
            let Some(slot) = slot else { return false };
            let limit = (slot.span_hz() * 0.47).max(1.0);
            let value = hz.clamp(-limit, limit);
            *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = Some(slot.clone());
            let result = slot.device.set_offset(value.round_ties_even() as i64);
            self.tune_gen.fetch_add(1, Ordering::SeqCst);
            slot.drain_queue();
            return result;
        }
        let sr = self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate as f64;
        let limit = (sr * 0.47).max(1.0);
        let value = hz.clamp(-limit, limit);
        *self.user_offset.lock().unwrap_or_else(|e| e.into_inner()) = value;
        let Some(chosen) = self.choose_slot(value) else { return false };
        let previous = self.active_slot();
        if let Some(prev) = previous.as_ref() {
            if !Arc::ptr_eq(prev, &chosen) {
                prev.st.lock().unwrap_or_else(|e| e.into_inner()).physical_offset = 0.0;
                prev.device.set_offset(0);
            }
        }
        if !previous
            .as_ref()
            .map(|p| Arc::ptr_eq(p, &chosen))
            .unwrap_or(false)
        {
            chosen.drain_queue();
        }
        let x = chosen.st.lock().unwrap_or_else(|e| e.into_inner()).x;
        let phys = value - x;
        chosen.st.lock().unwrap_or_else(|e| e.into_inner()).physical_offset = phys;
        let result = chosen.device.set_offset(phys.round_ties_even() as i64);
        *self.active.lock().unwrap_or_else(|e| e.into_inner()) = Some(chosen);
        result
    }

    async fn set_overlap(&self, percent: f64) -> bool {
        let value = percent;
        if !value.is_finite() || !(0.0..=50.0).contains(&value) {
            return false;
        }
        let mut patch = Map::new();
        patch.insert("multi_overlap_percent".into(), json!(value));
        config::global().save_receiver_settings(&patch);
        *self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()) = None;
        let _guard = self.topo_lock.lock().await;
        if self.closed() || !self.opened() {
            self.layout(true);
            return true;
        }
        self.layout(false);
        let connected = self.pano_slots(true);
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        if connected.len() >= 2 && center != 0 {
            self.retune_locked().await;
        } else {
            self.update_info();
        }
        eprintln!(
            "[multi] overlap {:.1}% -> span {:.3} MHz",
            value,
            self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate as f64 / 1e6
        );
        true
    }

    async fn set_device_config(
        &self,
        dev_id: Option<&str>,
        role: Option<&str>,
        sample_rate: Option<u32>,
    ) -> bool {
        if self.closed() {
            return false;
        }
        let target_id = dev_id.unwrap_or("").to_string();
        let slots = self.slot_snapshot();
        let Some(slot) = slots
            .iter()
            .find(|s| s.device.info().id == target_id)
            .cloned()
        else {
            return false;
        };
        let new_role: Option<String> = match role {
            Some(r) => {
                let v = r.trim().to_lowercase();
                if !matches!(v.as_str(), "both" | "spectrum" | "scan" | "uvd") {
                    return false;
                }
                Some(v)
            }
            None => None,
        };
        let requested_rate = match sample_rate {
            Some(v) => {
                if !(240_000..=MAX_RATE).contains(&v) {
                    return false;
                }
                Some(v)
            }
            None => None,
        };
        let _guard = self.topo_lock.lock().await;
        let mut changed = false;
        let old_role = slot.role();
        let mut became_uvd = false;
        let mut left_uvd = false;
        if new_role.as_deref() == Some("uvd") && old_role != "uvd" {
            let mut saved_roles = config::global().receiver_settings().device_roles;
            let saved_map: &mut HashMap<String, String> = &mut saved_roles;
            for other in &slots {
                if !Arc::ptr_eq(other, &slot) && other.role() == "uvd" {
                    other.st.lock().unwrap_or_else(|e| e.into_inner()).role = "both".into();
                    saved_map.insert(other.device.info().id, "both".into());
                    changed = true;
                }
            }
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).role = "uvd".into();
            saved_map.insert(slot.device.info().id, "uvd".into());
            let value = serde_json::to_value(&*saved_map).unwrap_or(json!({}));
            let mut patch = Map::new();
            patch.insert("device_roles".into(), value);
            config::global().save_receiver_settings(&patch);
            changed = true;
            became_uvd = true;
        } else if let Some(nr) = new_role.as_ref() {
            if *nr != old_role {
                slot.st.lock().unwrap_or_else(|e| e.into_inner()).role = nr.clone();
                changed = true;
                let mut saved_roles = config::global().receiver_settings().device_roles;
                saved_roles.insert(slot.device.info().id, nr.clone());
                let value = serde_json::to_value(&saved_roles).unwrap_or(json!({}));
                let mut patch = Map::new();
                patch.insert("device_roles".into(), value);
                config::global().save_receiver_settings(&patch);
                if old_role == "uvd" {
                    left_uvd = true;
                }
            }
        }

        let cur_role = slot.role();
        let target_rate: Option<u32> = if cur_role == "uvd" {
            Some(device_rate_target(&slot.device, Some(UVD_NOMINAL_RATE)))
        } else if let Some(rr) = requested_rate {
            Some(device_rate_target(&slot.device, Some(rr as f64)))
        } else if left_uvd {
            let pre = self.apply_preopen_rate_sync(&slot);
            Some(device_rate_target(&slot.device, Some(pre as f64)))
        } else {
            None
        };
        if let Some(tr) = target_rate {
            let old_rate = {
                let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                if st.desired_rate > 0 { st.desired_rate } else { slot.device.sample_rate() }
            };
            let current_rate = slot.device.sample_rate();
            if tr != old_rate || tr != current_rate {
                slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate = tr;
                changed = true;
                if cur_role != "uvd" && requested_rate.is_some() {
                    let mut saved_rates = config::global().receiver_settings().device_rates;
                    saved_rates.insert(slot.device.info().id, tr);
                    let value = serde_json::to_value(&saved_rates).unwrap_or(json!({}));
                    let mut patch = Map::new();
                    patch.insert("device_rates".into(), value);
                    config::global().save_receiver_settings(&patch);
                }
                if slot.connected() {
                    let _io = slot.io.lock().await;
                    let ok = slot.device.set_sample_rate(tr).await;
                    if !ok {
                        eprintln!("[multi] cannot set {} rate {tr}", slot.name());
                    }
                }
            }
        }

        if cur_role == "uvd" {
            {
                let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                st.target_center = UVD_FREQ_HZ;
                st.target_mode = "nfm".into();
                st.physical_offset = 0.0;
            }
            self.set_uvd_iq(&slot, true);
            if became_uvd || left_uvd {
                self.uvd.reset(false);
                *self
                    .uvd_last_total
                    .lock()
                    .unwrap_or_else(|e| e.into_inner()) = 0;
            }
        } else if left_uvd {
            self.uvd.reset(false);
            *self
                .uvd_last_total
                .lock()
                .unwrap_or_else(|e| e.into_inner()) = 0;
            let rec = self.iq_cu8_recording.load(Ordering::SeqCst);
            self.set_uvd_iq(&slot, rec);
        }

        if !changed {
            return true;
        }
        self.layout(false);
        if !self.opened() {
            self.update_info();
            return true;
        }
        if self.scanning() {
            let sa = self.scan_active_slot();
            if sa.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false) && !slot.connected() {
                *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = None;
            }
            self.retune_scan_locked().await;
        }
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        if center != 0 && !self.pano_slots(true).is_empty() {
            self.retune_locked().await;
        } else {
            self.update_info();
        }
        if slot.role() == "uvd" && slot.connected() {
            self.tune_device_slot(&slot, UVD_FREQ_HZ, "nfm", 0.0).await;
            slot.drain_queue();
        }
        eprintln!(
            "[multi] device {} config -> role={} rate={}",
            slot.name(),
            slot.role(),
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate
        );
        true
    }

    // -- data path ---------------------------------------------------------
    fn notify_failure(&self) {
        for slot in self.slot_snapshot() {
            if !slot.connected() {
                slot.device.notify_failure();
            }
        }
    }

    async fn read(&self) -> Result<AudioChunk, String> {
        if !self.opened() {
            return Err("multi device is not open".into());
        }
        loop {
            if self.closed() {
                return Err("multi: closed".into());
            }
            let slot: Option<Arc<Slot>> = if self.scanning() {
                let mut current = self.scan_active_slot();
                let valid = current
                    .as_ref()
                    .map(|s| s.connected() && self.is_scan_slot(s))
                    .unwrap_or(false);
                if !valid {
                    current = self.choose_scan_slot();
                    if current.is_some() {
                        *self.scan_active.lock().unwrap_or_else(|e| e.into_inner()) = current.clone();
                    }
                }
                current
            } else {
                let mut current = self.active_slot();
                if let Some(c) = current.as_ref() {
                    if !self.is_pano_slot(c) {
                        *self.active.lock().unwrap_or_else(|e| e.into_inner()) = None;
                        current = None;
                    }
                }
                current
            };
            let Some(slot) = slot else {
                let any_connected = self.slot_snapshot().iter().any(|s| s.connected());
                if any_connected {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                } else {
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }
                continue;
            };
            if !slot.connected() {
                let any_connected = self.slot_snapshot().iter().any(|s| s.connected());
                if any_connected {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                } else {
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }
                continue;
            }
            let item = queue_pop_timeout(&slot, Duration::from_millis(500)).await;
            let Some(item) = item else { continue };
            let current = if self.scanning() {
                self.scan_active_slot()
            } else {
                self.active_slot()
            };
            let same = current
                .as_ref()
                .map(|s| Arc::ptr_eq(s, &slot))
                .unwrap_or(false);
            if !same || !slot.connected() {
                continue;
            }
            match item {
                QueueItem::Error(msg) => {
                    if self.slot_snapshot().iter().any(|s| s.connected()) {
                        continue;
                    }
                    return Err(format!("multi: {}: {msg}", slot.name()));
                }
                QueueItem::Chunk(mut chunk) => {
                    let pano = self.pano_slots(true);
                    if pano.len() > 1 && pano.iter().any(|s| Arc::ptr_eq(s, &slot)) {
                        self.attach_stitched_spectrum(&slot, &mut chunk);
                    }
                    return Ok(chunk);
                }
            }
        }
    }

    async fn skip(&self) {
        tokio::time::sleep(Duration::from_millis(30)).await;
        let slot = if self.scanning() {
            self.scan_active_slot()
        } else {
            self.active_slot()
        };
        if let Some(s) = slot {
            s.drain_queue();
        }
    }

    async fn drain(&self) -> usize {
        let slot = if self.scanning() {
            self.scan_active_slot()
        } else {
            self.active_slot()
        };
        if let Some(s) = slot {
            s.drain_queue();
        }
        0
    }

    fn stitched_ready(&self, active: Option<&Arc<Slot>>) -> Vec<Arc<Slot>> {
        let pano = self.pano_slots(true);
        let active_key = active.map(|s| s.key());
        let mut ready: Vec<Arc<Slot>> = pano
            .into_iter()
            .filter(|s| {
                let st = s.st.lock().unwrap_or_else(|e| e.into_inner());
                if st.psd_db.as_ref().map(|p| p.len() > 1).unwrap_or(false) && st.span_hz > 0.0 {
                    if active_key == Some(s.key()) {
                        return true;
                    }
                    st.connected
                        && st
                            .psd_time
                            .map(|t| t.elapsed() < Duration::from_secs(3))
                            .unwrap_or(false)
                } else {
                    false
                }
            })
            .collect();
        ready.sort_by(|a, b| {
            let xa = a.st.lock().unwrap_or_else(|e| e.into_inner()).x;
            let xb = b.st.lock().unwrap_or_else(|e| e.into_inner()).x;
            xa.total_cmp(&xb)
        });
        ready
    }

    fn overlap_diff(prev: &StitchSnap, cur: &StitchSnap, prev_align: f64) -> Option<f64> {
        let span_p = if prev.psd_span_hz > 0.0 { prev.psd_span_hz } else { prev.span_hz };
        let span_c = if cur.psd_span_hz > 0.0 { cur.psd_span_hz } else { cur.span_hz };
        if !(span_p > 0.0) || !(span_c > 0.0) || prev.psd.is_empty() || cur.psd.is_empty() {
            return None;
        }
        let lo = (prev.x - span_p / 2.0).max(cur.x - span_c / 2.0);
        let hi = (prev.x + span_p / 2.0).min(cur.x + span_c / 2.0);
        if hi - lo < span_p.max(span_c) * 0.005 {
            return None;
        }
        let eps = (hi - lo) * 0.02;
        let start = lo + eps;
        let end = hi - eps;
        let mut ys = Vec::with_capacity(33);
        for i in 0..33 {
            ys.push(start + (end - start) * (i as f64) / 32.0);
        }
        let prev_f: Vec<f64> = prev.psd.iter().map(|v| *v as f64).collect();
        let cur_f: Vec<f64> = cur.psd.iter().map(|v| *v as f64).collect();
        let dp: Vec<f64> = ys.iter().map(|y| y - prev.x).collect();
        let dc: Vec<f64> = ys.iter().map(|y| y - cur.x).collect();
        let vp = sample_psd(&prev_f, span_p, &dp);
        let vc = sample_psd(&cur_f, span_c, &dc);
        let diffs: Vec<f64> = vp
            .iter()
            .zip(vc.iter())
            .map(|(a, b)| (a + prev_align) - b)
            .collect();
        let diff = median(&diffs);
        if !diff.is_finite() {
            return None;
        }
        Some(diff.clamp(-40.0, 40.0))
    }

    fn stitched_bytes(&self, ready: &[Arc<Slot>]) -> (Vec<u8>, f64) {
        if ready.is_empty() {
            return (Vec::new(), 0.0);
        }
        let mut snaps: Vec<StitchSnap> = Vec::with_capacity(ready.len());
        for slot in ready {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner()).clone();
            let psd = st.psd_db.unwrap_or_default();
            let span = if st.psd_span_hz > 0.0 { st.psd_span_hz } else { st.span_hz };
            snaps.push(StitchSnap {
                key: slot.key(),
                x: st.x,
                span_hz: st.span_hz,
                usable_hz: st.usable_hz,
                psd,
                psd_span_hz: span,
                psd_floor_db: st.psd_floor_db,
            });
        }
        let first_key = snaps[0].key;
        let mut raw_offsets: HashMap<SlotKey, f64> = HashMap::new();
        let mut use_floor_leveling = true;
        let mut floors: Vec<f64> = Vec::with_capacity(snaps.len());
        for s in &snaps {
            let floor = match s.psd_floor_db {
                Some(f) if f.is_finite() => Some(f),
                _ => {
                    if s.psd.is_empty() {
                        None
                    } else {
                        let vals: Vec<f64> = s.psd.iter().map(|v| *v as f64).collect();
                        let p = percentile(&vals, 25.0);
                        if p.is_finite() { Some(p) } else { None }
                    }
                }
            };
            floors.push(floor.unwrap_or(f64::NAN));
        }
        if floors.iter().all(|v| v.is_finite()) {
            let reference = floors[0];
            for (s, floor) in snaps.iter().zip(floors.iter()) {
                raw_offsets.insert(s.key, reference - *floor);
            }
        } else {
            use_floor_leveling = false;
        }
        if !use_floor_leveling {
            raw_offsets.insert(first_key, 0.0);
            for pair in snaps.windows(2) {
                let prev = &pair[0];
                let cur = &pair[1];
                let prev_off = *raw_offsets.get(&prev.key).unwrap_or(&0.0);
                let diff = Self::overlap_diff(prev, cur, prev_off);
                raw_offsets.insert(cur.key, prev_off + diff.unwrap_or(0.0));
            }
        }
        let mut offsets: HashMap<SlotKey, f64> = HashMap::new();
        {
            let mut level_guard = self.level_offsets.lock().unwrap_or_else(|e| e.into_inner());
            if level_guard.is_none() {
                *level_guard = Some(HashMap::new());
            }
            let level = level_guard.as_mut().unwrap();
            for s in &snaps {
                let target = *raw_offsets.get(&s.key).unwrap_or(&0.0);
                let value = if s.key == first_key {
                    0.0
                } else if let Some(old) = level.get(&s.key).copied() {
                    old + (target - old) * LEVEL_EMA
                } else {
                    target
                };
                offsets.insert(s.key, value);
                level.insert(s.key, value);
            }
        }
        let slices: Vec<StitchSlice> = snaps
            .iter()
            .map(|s| StitchSlice {
                x: s.x,
                span: if s.psd_span_hz > 0.0 { s.psd_span_hz } else { s.span_hz },
                usable: s.usable_hz,
                psd: s.psd.clone(),
                offset_db: *offsets.get(&s.key).unwrap_or(&0.0),
            })
            .collect();
        let half_span = *self.half_span.lock().unwrap_or_else(|e| e.into_inner());
        let bins = self.spectrum_bins.load(Ordering::SeqCst);
        let flatten = self.spectrum_flatten.load(Ordering::SeqCst);
        let panorama = stitch_psd(&slices, half_span, bins, flatten);
        (panorama, 2.0 * half_span)
    }

    fn attach_stitched_spectrum(&self, active: &Arc<Slot>, chunk: &mut AudioChunk) {
        let psd = extract_psd(chunk);
        if psd.is_none() && chunk.spectrum.as_ref().map(|s| s.is_empty()).unwrap_or(true) {
            return;
        }
        if let Some(psd) = psd {
            let span = if chunk.psd_span_hz > 0.0 {
                chunk.psd_span_hz
            } else if chunk.spectrum_span_hz > 0.0 {
                chunk.spectrum_span_hz
            } else {
                active.span_hz()
            };
            let mut st = active.st.lock().unwrap_or_else(|e| e.into_inner());
            st.psd_db = Some(psd);
            st.psd_span_hz = span;
            st.psd_time = Some(Instant::now());
        }
        let ready = self.stitched_ready(Some(active));
        if ready.is_empty() {
            return;
        }
        let (panorama, span) = self.stitched_bytes(&ready);
        chunk.spectrum_bins = panorama.len();
        chunk.spectrum = Some(panorama);
        chunk.spectrum_span_hz = span;
    }

    fn spectrum_source_separate(&self) -> bool {
        if !self.scanning() {
            return false;
        }
        let Some(sa) = self.scan_active_slot() else { return false };
        !self
            .pano_slots(true)
            .iter()
            .any(|s| Arc::ptr_eq(s, &sa))
    }

    fn extra_scan_views_list(self: &Arc<Self>) -> Vec<Arc<MultiScanSlotView>> {
        if !self.scanning() {
            return Vec::new();
        }
        let sa = self.scan_active_slot();
        let mut out = Vec::new();
        for slot in self.slot_snapshot() {
            if slot.role() != "scan" || !slot.connected() {
                continue;
            }
            if sa.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false) {
                continue;
            }
            out.push(Arc::new(MultiScanSlotView {
                core: self.clone(),
                slot: slot.clone(),
            }));
        }
        out
    }

    fn register_extra_scan_slot(&self, slot: &Arc<Slot>, active: bool) {
        let key = slot.key();
        let is_scan_active = self
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, slot))
            .unwrap_or(false);
        if active && self.scanning() && slot.connected() && !is_scan_active {
            self.extra_scan_slots
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .insert(key);
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).psd_time = None;
        } else {
            self.extra_scan_slots
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .remove(&key);
        }
    }

    async fn scan_tune(&self, slot: &Arc<Slot>, freq: u64, mode: &str) -> Result<(), String> {
        if !self.opened() {
            return Err("multi device is not open".into());
        }
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.target_center = freq;
            st.target_mode = if mode.is_empty() { "nfm".into() } else { mode.to_string() };
            st.physical_offset = 0.0;
        }
        self.tune_device_slot(slot, freq, mode, 0.0).await;
        slot.drain_queue();
        Ok(())
    }

    fn scan_set_bandwidth(&self, slot: &Arc<Slot>, hz: Option<u32>) {
        slot.st.lock().unwrap_or_else(|e| e.into_inner()).bandwidth_hz = hz;
        slot.device.set_bandwidth(hz);
    }

    fn scan_skip(&self, slot: &Arc<Slot>) {
        slot.drain_queue();
    }

    fn scan_drain(&self, slot: &Arc<Slot>) -> usize {
        slot.drain_queue();
        1
    }

    async fn scan_read(&self, slot: &Arc<Slot>) -> Result<AudioChunk, String> {
        if !self.opened() {
            return Err("multi device is not open".into());
        }
        loop {
            if self.closed() {
                return Err("multi: closed".into());
            }
            if !slot.connected() {
                return Err(format!("multi: {}: receiver unavailable", slot.name()));
            }
            let item = queue_pop_timeout(slot, Duration::from_secs(1)).await;
            match item {
                None => {
                    if self.closed() {
                        return Err("multi: closed".into());
                    }
                    if !slot.connected() {
                        return Err(format!("multi: {}: receiver unavailable", slot.name()));
                    }
                    continue;
                }
                Some(QueueItem::Error(msg)) => {
                    return Err(format!("multi: {}: {msg}", slot.name()));
                }
                Some(QueueItem::Chunk(chunk)) => return Ok(chunk),
            }
        }
    }

    fn listen_stream_separate(&self) -> bool {
        if !self.spectrum_source_separate() {
            return false;
        }
        let Some(slot) = self.active_slot() else { return false };
        let sa = self.scan_active_slot();
        slot.connected()
            && !sa.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false)
            && self.is_pano_slot(&slot)
    }

    async fn listen_read(&self) -> Result<Option<AudioChunk>, String> {
        if !self.listen_stream_separate() {
            return Ok(None);
        }
        let Some(slot) = self.active_slot() else { return Ok(None) };
        let item = queue_pop_timeout(&slot, Duration::from_millis(500)).await;
        if self.closed() {
            return Err("multi: closed".into());
        }
        if !self.listen_stream_separate() {
            return Ok(None);
        }
        let same = self
            .active_slot()
            .map(|s| Arc::ptr_eq(&s, &slot))
            .unwrap_or(false);
        if !same {
            return Ok(None);
        }
        match item {
            Some(QueueItem::Chunk(chunk)) => Ok(Some(chunk)),
            _ => Ok(None),
        }
    }

    fn panorama_frame(&self) -> Option<PanoramaFrame> {
        if !self.opened() {
            return None;
        }
        let ready = self.stitched_ready(None);
        if ready.is_empty() {
            return None;
        }
        let (data, span) = self.stitched_bytes(&ready);
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        let center = if center != 0 { center } else { 100_000_000 };
        let offset = *self.user_offset.lock().unwrap_or_else(|e| e.into_inner());
        let mode = self.mode.lock().unwrap_or_else(|e| e.into_inner()).clone();
        Some(PanoramaFrame {
            bins: data.len(),
            data,
            span_hz: span,
            freq: center,
            tuned: (center as f64 + offset).round_ties_even().max(0.0) as u64,
            offset,
            mode,
        })
    }

    // -- settings ----------------------------------------------------------
    fn set_spectrum_bins(&self, bins: usize) {
        if (128..=4096).contains(&bins) && bins.is_power_of_two() {
            if bins != self.spectrum_bins.load(Ordering::SeqCst) {
                self.spectrum_bins.store(bins, Ordering::SeqCst);
                for slot in self.slot_snapshot() {
                    slot.device.set_spectrum_bins(bins);
                }
            }
        }
    }

    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        if let Some(a) = avg {
            self.spectrum_avg.store(a.clamp(1, 12), Ordering::SeqCst);
        }
        if let Some(f) = flatten {
            self.spectrum_flatten.store(f, Ordering::SeqCst);
        }
        let avg = self.spectrum_avg.load(Ordering::SeqCst);
        let flatten = self.spectrum_flatten.load(Ordering::SeqCst);
        for slot in self.slot_snapshot() {
            slot.device.set_waterfall_config(Some(avg), Some(flatten));
        }
    }

    fn set_spectrum_fps(&self, fps: &str) {
        let normalized = config::normalize_spectrum_fps(Some(&json!(fps)));
        *self.spectrum_fps.lock().unwrap_or_else(|e| e.into_inner()) = normalized.clone();
        for slot in self.slot_snapshot() {
            slot.device.set_spectrum_fps(&normalized);
        }
    }

    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        if let Some(w) = window {
            *self.channel_filter_window.lock().unwrap_or_else(|e| e.into_inner()) =
                config::normalize_filter_window(w);
        }
        if let Some(o) = order {
            *self.channel_filter_order.lock().unwrap_or_else(|e| e.into_inner()) =
                config::normalize_filter_order(Some(&json!(o)));
        }
        if let Some(a) = audio {
            self.filter_audio.store(a, Ordering::SeqCst);
        }
        let w = self.channel_filter_window.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let o = *self.channel_filter_order.lock().unwrap_or_else(|e| e.into_inner());
        let a = self.filter_audio.load(Ordering::SeqCst);
        for slot in self.slot_snapshot() {
            slot.device.set_channel_filter(Some(&w), Some(o), Some(a));
        }
    }

    fn set_bandwidth(&self, hz: Option<u32>) {
        let value = match hz {
            None => None,
            Some(v) if (500..=250_000).contains(&v) => Some(v),
            Some(_) => return,
        };
        let targets: Vec<Arc<Slot>> = if !self.scanning() {
            *self.bandwidth_hz.lock().unwrap_or_else(|e| e.into_inner()) = value;
            let pano = self.pano_slots(true);
            if pano.is_empty() {
                self.slot_snapshot()
            } else {
                pano
            }
        } else {
            self.scan_active_slot().into_iter().collect()
        };
        for slot in targets {
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).bandwidth_hz = value;
            slot.device.set_bandwidth(value);
        }
    }

    async fn set_gain(&self, db: Option<f64>) -> bool {
        let limit = self.gain_max_db();
        let value: Option<f64> = match db {
            None => None,
            Some(v) => {
                if !v.is_finite() {
                    return false;
                }
                Some(v.clamp(0.0, limit))
            }
        };
        let mut ok = false;
        let settings = config::global().receiver_settings();
        let mut saved_gains = settings.device_gains;
        let mut saved_profiles = settings.device_gain_profiles;
        let mut saved_changed = false;
        let mut profiles_changed = false;
        for slot in self.slot_snapshot() {
            if slot.device.set_gain(value).await {
                ok = true;
                if slot.connected() {
                    let id = slot.device.info().id;
                    saved_gains.insert(id.clone(), value);
                    if saved_profiles.remove(&id).is_some() {
                        profiles_changed = true;
                    }
                    saved_changed = true;
                }
            }
        }
        if saved_changed || profiles_changed {
            let mut patch = Map::new();
            patch.insert(
                "device_gains".into(),
                serde_json::to_value(&saved_gains).unwrap_or(json!({})),
            );
            patch.insert(
                "device_gain_profiles".into(),
                serde_json::to_value(&saved_profiles).unwrap_or(json!({})),
            );
            config::global().save_receiver_settings(&patch);
        }
        if ok {
            *self.gain_db.lock().unwrap_or_else(|e| e.into_inner()) = value;
            self.info.lock().unwrap_or_else(|e| e.into_inner()).gain_db = value;
            *self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()) = None;
        }
        ok
    }

    async fn set_sample_rate(&self, hz: u32) -> bool {
        if hz < 240_000 {
            return false;
        }
        let current_span = self.info.lock().unwrap_or_else(|e| e.into_inner()).sample_rate;
        if current_span > 0 {
            let diff = (hz as f64 - current_span as f64).abs();
            if diff <= 1000f64.max(0.005 * current_span as f64) {
                return true;
            }
        }
        let max_rate = self.sample_rate_limit();
        if hz > max_rate {
            return false;
        }
        let pano = self.pano_slots(true);
        if pano.is_empty() {
            return false;
        }
        let active_count = pano.len().max(1);
        let per = hz as f64 / active_count as f64;
        let mut changed = false;
        let mut applied: Vec<(String, u32)> = Vec::new();
        let _guard = self.topo_lock.lock().await;
        for slot in &pano {
            let target = device_rate_target(&slot.device, Some(per));
            slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate = target;
            if !slot.connected() {
                continue;
            }
            let res = {
                let _io = slot.io.lock().await;
                slot.device.set_sample_rate(target).await
            };
            if res {
                applied.push((slot.device.info().id, target));
                changed = true;
            }
        }
        if !changed {
            return false;
        }
        if !applied.is_empty() {
            let mut saved_rates = config::global().receiver_settings().device_rates;
            for (id, rate) in &applied {
                saved_rates.insert(id.clone(), *rate);
            }
            let map_value = serde_json::to_value(&saved_rates).unwrap_or(json!({}));
            let mut patch = Map::new();
            patch.insert("device_rates".into(), map_value);
            config::global().save_receiver_settings(&patch);
        }
        let rates: Vec<u32> = pano
            .iter()
            .map(|s| s.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate)
            .collect();
        let base = if rates.is_empty() {
            0
        } else {
            py_round(rates.iter().map(|v| *v as f64).sum::<f64>() / rates.len() as f64).max(0) as u32
        };
        self.base_sample_rate.store(base, Ordering::SeqCst);
        self.layout(false);
        *self.level_offsets.lock().unwrap_or_else(|e| e.into_inner()) = None;
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        if center != 0 && !self.pano_slots(true).is_empty() {
            self.retune_locked().await;
        }
        true
    }

    // -- reporting ---------------------------------------------------------
    fn describe_devices(&self) -> Vec<Value> {
        let mut out = Vec::new();
        let pano_ids: HashSet<SlotKey> = self.pano_slots(false).iter().map(|s| s.key()).collect();
        let scanning = self.scanning();
        let scan_active = self.scan_active_slot();
        let scan_target = self.scan_target.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let extra = self.extra_scan_slots.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let active = self.active_slot();
        let center = *self.center.lock().unwrap_or_else(|e| e.into_inner());
        for slot in self.slot_snapshot() {
            let key = slot.key();
            let info = slot.device.info();
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner()).clone();
            let mut item = serde_json::to_value(&info).unwrap_or_else(|_| json!({}));
            if let Some(gp) = slot.device.gain_profile() {
                if let (Some(obj), Some(extra)) = (item.as_object_mut(), gp.to_json().as_object()) {
                    for (k, v) in extra {
                        obj.insert(k.clone(), v.clone());
                    }
                }
            }
            if let Some(hw) = slot.device.hardware_options() {
                if let (Some(obj), Some(extra)) = (item.as_object_mut(), hw.as_object()) {
                    for (k, v) in extra {
                        obj.insert(k.clone(), v.clone());
                    }
                }
            }
            let dev_sr = slot.device.sample_rate();
            let current_rate = if st.desired_rate > 0 {
                st.desired_rate
            } else if dev_sr > 0 {
                dev_sr
            } else if info.sample_rate > 0 {
                info.sample_rate as u32
            } else {
                0
            };
            let is_scan_active = scanning
                && scan_active.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false);
            let center_hz: i64 = if is_scan_active && scan_target.is_some() {
                scan_target.as_ref().unwrap().0 as i64
            } else if st.role == "uvd" {
                UVD_FREQ_HZ as i64
            } else if pano_ids.contains(&key) {
                if center != 0 {
                    py_round(center as f64 + st.x)
                } else {
                    st.target_center as i64
                }
            } else if st.target_center != 0 {
                st.target_center as i64
            } else {
                center as i64
            };
            let is_active = active.as_ref().map(|s| Arc::ptr_eq(s, &slot)).unwrap_or(false);
            let role_label = if st.role == "uvd" {
                "uvd"
            } else if is_active {
                "active"
            } else {
                "panorama"
            };
            let scan_active_flag = scanning && (is_scan_active || extra.contains(&key));
            let age_ms = st.psd_time.map(|t| t.elapsed().as_millis() as i64);
            let rate_choices = device_rate_choices(&slot.device, current_rate);
            if let Some(obj) = item.as_object_mut() {
                obj.insert("sample_rate".into(), json!(current_rate));
                obj.insert("role".into(), json!(role_label));
                obj.insert("work_role".into(), json!(st.role));
                obj.insert("active".into(), json!(is_active));
                obj.insert("scan_active".into(), json!(scan_active_flag));
                obj.insert("in_panorama".into(), json!(pano_ids.contains(&key)));
                obj.insert("connected".into(), json!(st.connected));
                obj.insert("error".into(), json!(st.error));
                obj.insert("center_hz".into(), json!(center_hz));
                obj.insert("desired_rate".into(), json!(current_rate));
                obj.insert("rate_choices".into(), json!(rate_choices));
                obj.insert("slice_offset_hz".into(), json!(round1(st.x)));
                obj.insert("span_hz".into(), json!(round1(st.span_hz)));
                obj.insert("usable_hz".into(), json!(round1(st.usable_hz)));
                obj.insert("gain_max_db".into(), json!(round1(slot.device.gain_max_db())));
                obj.insert("bandwidth_hz".into(), json!(st.bandwidth_hz));
                obj.insert("psd_age_ms".into(), json!(age_ms));
                obj.insert("level_db".into(), json!(st.level_db.map(round1)));
                obj.insert("psd_floor_db".into(), json!(st.psd_floor_db.map(round1)));
                obj.insert("noise_density_db".into(), json!(st.noise_density_db.map(round1)));
            }
            out.push(item);
        }
        out
    }

    fn last_error_string(&self) -> String {
        let slots = self.slot_snapshot();
        let joined = slots
            .iter()
            .filter_map(|s| {
                let e = s.st.lock().unwrap_or_else(|e| e.into_inner()).error.clone();
                if e.is_empty() { None } else { Some(format!("{}: {e}", s.name())) }
            })
            .collect::<Vec<_>>()
            .join("; ");
        if !joined.is_empty() {
            return joined;
        }
        self.last_error.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }
}

// ---------------------------------------------------------------------------
// Pump task
// ---------------------------------------------------------------------------
async fn pump(core: Arc<Core>, slot: Arc<Slot>) {
    let is_b200 = slot.device.info().driver.eq_ignore_ascii_case("b200");
    let mut consecutive_failures: u32 = 0;
    loop {
        if core.closed() {
            break;
        }
        let msg = match pump_once(&core, &slot).await {
            Ok(()) => {
                consecutive_failures = 0;
                continue;
            }
            Err(msg) => {
                consecutive_failures = consecutive_failures.saturating_add(1);
                msg
            }
        };
        if core.closed() {
            break;
        }
        let key = slot.key();
        let was_connected = slot.connected();
        let is_scan_target = core
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, &slot))
            .unwrap_or(false)
            || core.extra_scan_contains(key);
        let is_active = core.active_slot().map(|s| Arc::ptr_eq(&s, &slot)).unwrap_or(false);
        let was_active = is_active || (core.scanning() && is_scan_target);
        core.extra_scan_remove(key);
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.connected = false;
            st.error = msg.clone();
        }
        if slot.role() == "uvd" {
            core.uvd.reset(true);
        }
        let _ = slot.device.close().await;
        let notify_now = if was_connected {
            true
        } else {
            let mut map = core.last_reconn_notify.lock().unwrap_or_else(|e| e.into_inner());
            let last = map.get(&key).copied();
            if last.map(|t| t.elapsed() >= Duration::from_secs(8)).unwrap_or(true) {
                map.insert(key, Instant::now());
                true
            } else {
                false
            }
        };
        if notify_now {
            slot.device.notify_failure();
        }
        if !core.closed() {
            if was_connected {
                eprintln!("[multi] {} unavailable ({msg}); retrying", slot.name());
                core.on_topology_change().await;
                if was_active {
                    slot.drain_queue();
                    slot.enqueue(QueueItem::Error(msg));
                }
            } else {
                // still unavailable
            }
            // UHD B200 firmware/FPGA reload after a physical replug needs
            // several seconds to re-enumerate.  Retrying every second while
            // the FX3 is still in firmware-load mode makes UHD fail with
            // "ihex_reader::read(): record handler returned failure code".
            let retry_secs = if is_b200 {
                match consecutive_failures {
                    0 | 1 => 3,
                    2 => 6,
                    _ => 8,
                }
            } else {
                1
            };
            tokio::time::sleep(Duration::from_secs(retry_secs)).await;
        }
    }
}

async fn pump_once(core: &Arc<Core>, slot: &Arc<Slot>) -> Result<(), String> {
    if !slot.connected() {
        // -- (re)connect a slot ------------------------------------------------
        let guard = slot.io.lock().await;
        core.apply_preopen_rate(slot, None).await;
        let opened = core.apply_preopen_rate_and_open(slot).await;
        if let Err(msg) = opened {
            let _ = slot.device.close().await;
            drop(guard);
            return Err(msg);
        }
        // Re-apply settings lost by the reconnect.
        let desired = slot.st.lock().unwrap_or_else(|e| e.into_inner()).desired_rate;
        if desired != 0 {
            let ok = slot.device.set_sample_rate(desired).await;
            if !ok {
                eprintln!(
                    "[multi] cannot set {} sample rate on reconnect: {desired}",
                    slot.name()
                );
            }
        }
        core.apply_saved_gain(slot).await;
        core.apply_saved_options(slot).await;
        let bins = core.spectrum_bins.load(Ordering::SeqCst);
        let avg = core.spectrum_avg.load(Ordering::SeqCst);
        let flatten = core.spectrum_flatten.load(Ordering::SeqCst);
        slot.device.set_spectrum_bins(bins);
        slot.device.set_waterfall_config(Some(avg), Some(flatten));
        let slot_bw = {
            // Never hold slot.st while calling a Core helper: pano_slots()
            // locks slot.st again and would self-deadlock this worker (and
            // freeze the whole REST/WS API).
            let current = slot
                .st
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .bandwidth_hz;
            if current.is_some() {
                current
            } else if core.is_pano_slot(slot) {
                *core.bandwidth_hz.lock().unwrap_or_else(|e| e.into_inner())
            } else {
                None
            }
        };
        if let Some(bw) = slot_bw {
            slot.device.set_bandwidth(Some(bw));
        }
        let (mut center, mut mode, mut phys) = {
            let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            (
                st.target_center,
                st.target_mode.clone(),
                st.physical_offset,
            )
        };
        if core.scanning() {
            let sa = core.scan_active_slot();
            if sa.as_ref().map(|s| Arc::ptr_eq(s, slot)).unwrap_or(false) {
                if let Some((tc, tm)) = core
                    .scan_target
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .clone()
                {
                    center = tc;
                    mode = tm;
                    phys = 0.0;
                }
            }
        }
        let (center, mode, phys) = (center, mode, phys);
        slot.device.tune(center, &mode).await?;
        slot.device.set_offset(phys.round_ties_even() as i64);
        let role = slot.role();
        if role == "uvd" {
            core.set_uvd_iq(slot, true);
        }
        drop(guard);
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.connected = true;
            st.error.clear();
            st.psd_db = None;
            st.psd_span_hz = 0.0;
            st.psd_time = None;
        }
        eprintln!("[multi] {} connected", slot.name());
        core.on_slot_connected(slot).await;
        return Ok(());
    }

    let gen = core.tune_gen.load(Ordering::SeqCst);
    let role = slot.role();
    if role == "uvd" {
        slot.device.set_compute_mode("skip");
        core.set_uvd_iq(slot, true);
        let chunk = {
            let _guard = slot.io.lock().await;
            slot.device.read().await?
        };
        tokio::task::yield_now().await;
        if core.closed() {
            return Ok(());
        }
        if gen != core.tune_gen.load(Ordering::SeqCst) || slot.role() != "uvd" {
            return Ok(());
        }
        if let Some(raw) = chunk.iq_cu8.as_ref() {
            if !raw.is_empty() {
                let rate = {
                    let dev_rate = slot.device.sample_rate();
                    if dev_rate > 0 {
                        dev_rate
                    } else {
                        let st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
                        if st.desired_rate > 0 {
                            st.desired_rate
                        } else {
                            UVD_NOMINAL_RATE as u32
                        }
                    }
                };
                let _ = core.uvd.feed(raw, rate as f64);
            }
        }
        core.publish_uvd(false);
        return Ok(());
    }

    let iq_tap = core.iq_tap_matches(slot);
    let mut mode = core.slot_compute_mode(slot);
    if iq_tap && mode == "skip" {
        mode = "spectrum";
    }
    let is_scan_like = core.scanning()
        && (core
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, slot))
            .unwrap_or(false)
            || core.extra_scan_contains(slot.key()));
    if mode == "skip" || (!iq_tap && (mode == "full" || mode == "spectrum") && is_scan_like && slot.queue_len() >= 2) {
        {
            let _guard = slot.io.lock().await;
            slot.device.skip().await?;
        }
        if core.closed() {
            return Ok(());
        }
        tokio::time::sleep(Duration::from_millis(2)).await;
        return Ok(());
    }
    slot.device.set_compute_mode(mode);
    let chunk = {
        let _guard = slot.io.lock().await;
        slot.device.read().await?
    };
    tokio::task::yield_now().await;
    if core.closed() {
        return Ok(());
    }
    if gen != core.tune_gen.load(Ordering::SeqCst) {
        return Ok(());
    }
    if iq_tap {
        if let Some(raw) = chunk.iq_cu8.as_ref() {
            if !raw.is_empty() {
                core.tap_iq(&slot.device.info().id, raw);
            }
        }
    }
    if let Some(psd) = extract_psd(&chunk) {
        let psd_span = if chunk.psd_span_hz > 0.0 {
            chunk.psd_span_hz
        } else if chunk.spectrum_span_hz > 0.0 {
            chunk.spectrum_span_hz
        } else {
            slot.span_hz()
        };
        {
            let mut st = slot.st.lock().unwrap_or_else(|e| e.into_inner());
            st.psd_db = Some(psd.clone());
            st.psd_span_hz = psd_span;
            st.psd_time = Some(Instant::now());
            if let Some(density) = psd_noise_density_db(&psd, psd_span) {
                st.noise_density_db = Some(match st.noise_density_db {
                    None => density,
                    Some(old) => old * 0.8 + density * 0.2,
                });
            }
            let vals: Vec<f64> = psd.iter().map(|v| *v as f64).collect();
            let floor = percentile(&vals, 25.0);
            if floor.is_finite() {
                st.psd_floor_db = Some(floor);
            }
        }
    }
    if chunk.rssi.is_finite() {
        slot.st.lock().unwrap_or_else(|e| e.into_inner()).level_db = Some(chunk.rssi);
    }
    let is_active = core.active_slot().map(|s| Arc::ptr_eq(&s, slot)).unwrap_or(false);
    let is_scan = core.scanning()
        && (core
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, slot))
            .unwrap_or(false)
            || core.extra_scan_contains(slot.key()));
    if is_active || is_scan {
        slot.enqueue(QueueItem::Chunk(chunk));
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// MultiScanSlotView: scan-engine facade for an extra scan-role receiver
// ---------------------------------------------------------------------------
pub struct MultiScanSlotView {
    core: Arc<Core>,
    pub(crate) slot: Arc<Slot>,
}

impl MultiScanSlotView {
    pub fn raw_device(&self) -> Arc<dyn SdrDevice> {
        self.slot.device.clone()
    }

    pub fn device_id(&self) -> String {
        self.slot.device.info().id
    }

    pub fn slot_key(&self) -> SlotKey {
        self.slot.key()
    }
}

#[async_trait]
impl SdrDevice for MultiScanSlotView {
    fn info(&self) -> SdrInfo {
        let mut info = self.slot.device.info();
        info.connected = self.slot.connected();
        info
    }
    fn is_multi(&self) -> bool {
        true
    }
    fn set_scan_spectrum_only(&self, active: bool) -> bool {
        self.core.set_wideband_scan_slot(&self.slot, active);
        true
    }
    fn wideband_raw_source(&self) -> Option<Arc<dyn SdrDevice>> {
        Some(self.slot.device.clone())
    }
    async fn open(&self) -> Result<(), String> {
        if !self.slot.connected() {
            return Err(format!("{} is not connected", self.slot.name()));
        }
        self.core.register_extra_scan_slot(&self.slot, true);
        Ok(())
    }
    async fn close(&self) -> Result<(), String> {
        self.core.register_extra_scan_slot(&self.slot, false);
        self.core.set_wideband_scan_slot(&self.slot, false);
        self.slot.drain_queue();
        Ok(())
    }
    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        self.core.scan_tune(&self.slot, freq, mode).await
    }
    fn set_offset(&self, _hz: i64) -> bool {
        true
    }
    async fn read(&self) -> Result<AudioChunk, String> {
        self.core.scan_read(&self.slot).await
    }
    async fn skip(&self) -> Result<(), String> {
        self.core.scan_skip(&self.slot);
        tokio::time::sleep(Duration::from_millis(10)).await;
        Ok(())
    }
    async fn drain(&self) -> Result<usize, String> {
        Ok(self.core.scan_drain(&self.slot))
    }
    fn set_bandwidth(&self, hz: Option<u32>) {
        self.core.scan_set_bandwidth(&self.slot, hz);
    }
    fn last_error(&self) -> String {
        self.slot.st.lock().unwrap_or_else(|e| e.into_inner()).error.clone()
    }
}

// ---------------------------------------------------------------------------
// MultiDevice
// ---------------------------------------------------------------------------
pub struct MultiDevice {
    pub(crate) core: Arc<Core>,
}

impl MultiDevice {
    pub fn new(devices: Vec<Arc<dyn SdrDevice>>) -> Self {
        Self { core: Core::new(devices) }
    }

    pub fn slot_count(&self) -> usize {
        self.core.slot_snapshot().len()
    }

    pub fn slot_ids(&self) -> Vec<String> {
        self.core.slot_snapshot().iter().map(|s| s.device.info().id).collect()
    }

    pub fn is_closed(&self) -> bool {
        self.core.closed()
    }

    pub async fn add_device(&self, device: Arc<dyn SdrDevice>) -> bool {
        self.core.add_device(device, None).await
    }

    pub async fn remove_device(&self, dev_id: &str) -> bool {
        self.core.remove_device(dev_id).await
    }

    pub fn set_uvd_publisher<F: Fn(Value) + Send + Sync + 'static>(&self, callback: F) {
        *self.core.uvd_publisher.lock().unwrap_or_else(|e| e.into_inner()) = Some(Arc::new(callback));
    }

    pub async fn set_overlap(&self, percent: f64) -> bool {
        self.core.set_overlap(percent).await
    }

    pub async fn set_device_config(
        &self,
        dev_id: Option<&str>,
        role: Option<&str>,
        sample_rate: Option<u32>,
    ) -> bool {
        self.core.set_device_config(dev_id, role, sample_rate).await
    }

    /// Current role of each slot (tests / diagnostics).
    pub fn slot_roles(&self) -> Vec<(String, String)> {
        self.core
            .slot_snapshot()
            .iter()
            .map(|s| (s.device.info().id, s.role()))
            .collect()
    }

    /// (device id, last slot error) for every slot (hot-plug recovery).
    pub fn slot_errors(&self) -> Vec<(String, String)> {
        self.core
            .slot_snapshot()
            .iter()
            .map(|s| {
                (
                    s.device.info().id,
                    s.st.lock().unwrap_or_else(|e| e.into_inner()).error.clone(),
                )
            })
            .collect()
    }

    /// Info of every slot in order (hot-plug watcher / diagnostics).
    pub fn slot_infos(&self) -> Vec<SdrInfo> {
        self.core
            .slot_snapshot()
            .iter()
            .map(|s| s.device.info())
            .collect()
    }

    /// (device id, slot pump connected state).  Unlike `info.connected` this
    /// stays false until the worker has finished open *and* tune, so discovery
    /// can avoid touching slots that are still opening/reconnecting.
    pub fn slot_connected_states(&self) -> Vec<(String, bool)> {
        self.core
            .slot_snapshot()
            .iter()
            .map(|s| (s.device.info().id, s.connected()))
            .collect()
    }

    /// (device_id, "host:port") for rtl_tcp network receivers.
    pub fn slot_rtl_endpoints(&self) -> Vec<(String, String)> {
        self.core
            .slot_snapshot()
            .iter()
            .filter_map(|s| {
                s.device
                    .rtl_endpoint()
                    .map(|ep| (s.device.info().id, ep))
            })
            .collect()
    }
}

#[async_trait]
impl SdrDevice for MultiDevice {
    fn info(&self) -> SdrInfo {
        self.core.info()
    }
    fn sample_rate(&self) -> u32 {
        self.core.info().sample_rate as u32
    }
    fn is_multi(&self) -> bool {
        true
    }
    fn last_error(&self) -> String {
        self.core.last_error_string()
    }
    fn set_scan_spectrum_only(&self, active: bool) -> bool {
        self.core.set_scan_spectrum_only(active);
        true
    }
    fn wideband_slot_entries(&self) -> Option<Vec<WidebandSlotEntry>> {
        Some(self.core.wideband_slot_entries())
    }
    fn wideband_slot_view(&self, key: usize) -> Option<Arc<dyn SdrDevice>> {
        self.core.wideband_slot_view(key)
    }
    fn set_scanning(&self, active: bool) {
        self.core.set_scanning(active);
    }
    fn spectrum_source_separate(&self) -> bool {
        self.core.spectrum_source_separate()
    }
    fn listen_stream_separate(&self) -> bool {
        self.core.listen_stream_separate()
    }
    async fn listen_read(&self) -> Result<Option<AudioChunk>, String> {
        self.core.listen_read().await
    }
    fn panorama_frame(&self) -> Option<PanoramaFrame> {
        self.core.panorama_frame()
    }
    fn panorama_slices(&self) -> Vec<Value> {
        self.core.panorama_slices()
    }
    fn span_choices(&self) -> Vec<Value> {
        self.core.span_choices()
    }
    fn extra_scan_views(&self) -> Vec<Arc<dyn SdrDevice>> {
        self.core
            .extra_scan_views_list()
            .into_iter()
            .map(|v| v as Arc<dyn SdrDevice>)
            .collect()
    }
    fn iq_capable(&self) -> bool {
        self.core.iq_capable()
    }
    fn gain_max_db(&self) -> f64 {
        self.core.gain_max_db()
    }
    fn iq_record_devices(&self) -> Vec<Value> {
        self.core.iq_record_devices()
    }
    fn iq_tap_available(&self) -> bool {
        true
    }
    async fn iq_tap_chunk(&self) -> Option<Vec<u8>> {
        self.core.iq_tap_chunk().await
    }
    async fn iq_tap_tagged_chunk(&self) -> Option<(String, Vec<u8>)> {
        self.core.iq_tap_tagged_chunk().await
    }
    fn try_iq_tap_chunk(&self) -> Option<(String, Vec<u8>)> {
        self.core.try_iq_tap_chunk()
    }
    fn set_iq_recording_selected(&self, enabled: bool, device_id: Option<&str>) {
        self.core.set_iq_recording_selected(enabled, device_id);
    }
    fn set_iq_recording_selected_many(&self, enabled: bool, device_ids: &[String]) {
        self.core.set_iq_recording_selected_many(enabled, device_ids);
    }
    fn sample_rate_limit(&self) -> u32 {
        self.core.sample_rate_limit()
    }
    fn base_sample_rate(&self) -> u32 {
        self.core.base_sample_rate()
    }
    fn uvd_snapshot(&self) -> Option<Value> {
        Some(self.core.uvd_snapshot())
    }
    fn set_uvd_publisher(&self, publisher: Arc<dyn Fn(Value) + Send + Sync>) {
        *self.core.uvd_publisher.lock().unwrap_or_else(|e| e.into_inner()) = Some(publisher);
    }
    fn describe_devices(&self) -> Option<Vec<Value>> {
        Some(self.core.describe_devices())
    }
    async fn set_multi_overlap(&self, percent: f64) -> bool {
        self.core.set_overlap(percent).await
    }
    async fn apply_device_config(
        &self,
        id: Option<&str>,
        role: Option<&str>,
        sample_rate: Option<u32>,
    ) -> Option<bool> {
        Some(self.core.set_device_config(id, role, sample_rate).await)
    }
    fn set_iq_recording_enabled(&self, enabled: bool) {
        self.core.set_iq_recording_selected(enabled, None);
    }
    fn set_spectrum_bins(&self, bins: usize) {
        self.core.set_spectrum_bins(bins);
    }
    fn set_waterfall_config(&self, avg: Option<u32>, flatten: Option<bool>) {
        self.core.set_waterfall_config(avg, flatten);
    }
    fn set_spectrum_fps(&self, fps: &str) {
        self.core.set_spectrum_fps(fps);
    }
    fn set_channel_filter(&self, window: Option<&str>, order: Option<i64>, audio: Option<bool>) {
        self.core.set_channel_filter(window, order, audio);
    }
    fn set_bandwidth(&self, hz: Option<u32>) {
        self.core.set_bandwidth(hz);
    }
    fn set_offset(&self, hz: i64) -> bool {
        self.core.set_offset(hz as f64)
    }
    async fn set_gain(&self, db: Option<f64>) -> bool {
        self.core.set_gain(db).await
    }
    async fn set_device_gain_profile(
        &self,
        id: Option<&str>,
        lna_db: Option<f64>,
        vga_db: Option<f64>,
        amp: Option<bool>,
    ) -> bool {
        self.core
            .set_device_gain_profile(id, lna_db, vga_db, amp)
            .await
    }
    fn hardware_options(&self) -> Option<Value> {
        None
    }
    async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
        self.core.set_device_option(None, key, value).await
    }
    async fn set_device_option(
        &self,
        id: Option<&str>,
        key: &str,
        value: &Value,
    ) -> bool {
        self.core.set_device_option(id, key, value).await
    }
    async fn set_sample_rate(&self, hz: u32) -> bool {
        self.core.set_sample_rate(hz).await
    }
    fn notify_failure(&self) {
        self.core.notify_failure();
    }

    async fn open(&self) -> Result<(), String> {
        self.core.open().await
    }
    async fn close(&self) -> Result<(), String> {
        self.core.close().await;
        Ok(())
    }
    async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
        self.core.tune(freq, mode).await
    }
    async fn read(&self) -> Result<AudioChunk, String> {
        self.core.read().await
    }
    async fn skip(&self) -> Result<(), String> {
        self.core.skip().await;
        Ok(())
    }
    async fn drain(&self) -> Result<usize, String> {
        Ok(self.core.drain().await)
    }
}

// ---------------------------------------------------------------------------
// Tests (no hardware required)
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;
    use crate::config;
    use async_trait::async_trait;
    use serde_json::json;
    use std::sync::atomic::AtomicU32;
    use std::sync::Mutex as StdMutex;

    static TEST_LOCK: StdMutex<()> = StdMutex::new(());
    static INIT_LOCK: StdMutex<()> = StdMutex::new(());

    fn ensure_cfg() {
        let _g = INIT_LOCK.lock().unwrap();
        if !config::is_initialized() {
            let dir = std::env::temp_dir().join(format!(
                "sdrscan-rust-multi-tests-{}",
                std::process::id()
            ));
            let _ = std::fs::create_dir_all(&dir);
            std::env::set_var("SDRSCAN_HOME", &dir);
            config::Config::init();
        }
    }

    fn reset_settings() {
        ensure_cfg();
        let mut p = serde_json::Map::new();
        p.insert("device_roles".into(), json!({}));
        p.insert("device_rates".into(), json!({}));
        p.insert("device_gains".into(), json!({}));
        p.insert("device_gain_profiles".into(), json!({}));
        p.insert("device_options".into(), json!({}));
        p.insert("multi_overlap_percent".into(), json!(25.0));
        p.insert("sample_rate".into(), json!(2_400_000));
        p.insert("spectrum_fft".into(), json!(1024));
        p.insert("spectrum_avg".into(), json!(8));
        p.insert("spectrum_flatten".into(), json!(false));
        p.insert("spectrum_flatten_ver".into(), json!(2));
        p.insert("spectrum_fps".into(), json!("30"));
        p.insert("channel_filter_window".into(), json!("blackman-harris-4"));
        p.insert("channel_filter_order".into(), json!(0));
        p.insert("filter_audio".into(), json!(true));
        config::global().save_receiver_settings(&p);
    }

    struct FakeSdr {
        info: Mutex<SdrInfo>,
        sr: AtomicU32,
        gain_db: Mutex<Option<f64>>,
        gain_calls: Mutex<Vec<Option<f64>>>,
        tuned: Mutex<Vec<(u64, String)>>,
        offsets: Mutex<Vec<i64>>,
        iq_enabled: AtomicBool,
        compute_modes: Mutex<Vec<String>>,
        iq_chunks: Mutex<VecDeque<Vec<u8>>>,
        options: Mutex<HashMap<String, Value>>,
    }

    impl FakeSdr {
        fn new(id: &str, name: &str, driver: &str, rate: u32, max_rate: u32) -> Arc<Self> {
            Arc::new(Self {
                info: Mutex::new(SdrInfo {
                    id: id.into(),
                    name: name.into(),
                    driver: driver.into(),
                    min_freq: 24_000_000,
                    max_freq: 6_000_000_000,
                    sample_rate: rate as u64,
                    connected: false,
                    tuner: driver.into(),
                    max_sample_rate: max_rate as u64,
                    gain_db: None,
                }),
                sr: AtomicU32::new(rate),
                gain_db: Mutex::new(None),
                gain_calls: Mutex::new(Vec::new()),
                tuned: Mutex::new(Vec::new()),
                offsets: Mutex::new(Vec::new()),
                iq_enabled: AtomicBool::new(false),
                compute_modes: Mutex::new(Vec::new()),
                iq_chunks: Mutex::new(VecDeque::new()),
                options: Mutex::new(HashMap::new()),
            })
        }

        fn push_iq(&self, raw: Vec<u8>) {
            self.iq_chunks
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .push_back(raw);
        }

        fn gain_db(&self) -> Option<f64> {
            *self.gain_db.lock().unwrap()
        }

        fn last_tuned(&self) -> Option<(u64, String)> {
            self.tuned.lock().unwrap().last().cloned()
        }
    }

    #[async_trait]
    impl SdrDevice for FakeSdr {
        fn info(&self) -> SdrInfo {
            self.info.lock().unwrap().clone()
        }
        fn sample_rate(&self) -> u32 {
            self.sr.load(Ordering::SeqCst)
        }
        fn normalize_sample_rate(&self, hz: u32) -> u32 {
            if self.info.lock().unwrap().driver == "hackrf" {
                hz.clamp(2_000_000, 20_000_000)
            } else {
                hz
            }
        }
        async fn open(&self) -> Result<(), String> {
            self.info.lock().unwrap().connected = true;
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            self.info.lock().unwrap().connected = false;
            Ok(())
        }
        async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
            self.tuned.lock().unwrap().push((freq, mode.to_string()));
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            tokio::time::sleep(Duration::from_millis(5)).await;
            let iq_cu8 = self
                .iq_chunks
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .pop_front();
            Ok(AudioChunk {
                pcm: Vec::new(),
                rssi: -50.0,
                ts: 0.0,
                iq_cu8,
                ..Default::default()
            })
        }
        async fn skip(&self) -> Result<(), String> {
            tokio::time::sleep(Duration::from_millis(2)).await;
            Ok(())
        }
        fn set_offset(&self, hz: i64) -> bool {
            self.offsets.lock().unwrap().push(hz);
            true
        }
        async fn set_gain(&self, db: Option<f64>) -> bool {
            *self.gain_db.lock().unwrap() = db;
            self.gain_calls.lock().unwrap().push(db);
            if let Ok(mut i) = self.info.lock() {
                i.gain_db = db;
            }
            true
        }
        async fn set_sample_rate(&self, hz: u32) -> bool {
            if hz == 0 {
                return false;
            }
            self.sr.store(hz, Ordering::SeqCst);
            self.info.lock().unwrap().sample_rate = hz as u64;
            true
        }
        fn set_compute_mode(&self, mode: &str) {
            self.compute_modes.lock().unwrap().push(mode.to_string());
        }
        fn set_iq_recording_enabled(&self, enabled: bool) {
            self.iq_enabled.store(enabled, Ordering::SeqCst);
        }
        fn hardware_options(&self) -> Option<Value> {
            let opts = self.options.lock().unwrap_or_else(|e| e.into_inner()).clone();
            Some(json!({
                "bias_tee": opts.get("bias_tee").cloned().unwrap_or(json!(false)),
                "bias_tee_supported": true,
                "baseband_filter_hz": opts
                    .get("baseband_filter_hz")
                    .cloned()
                    .unwrap_or(Value::Null),
                "baseband_filter_supported": true,
                "baseband_filter_choices": [1_750_000u32, 10_000_000u32],
            }))
        }
        async fn set_hardware_option(&self, key: &str, value: &Value) -> bool {
            self.options
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .insert(key.to_string(), value.clone());
            true
        }
    }

    fn make_multi(devices: Vec<Arc<dyn SdrDevice>>) -> Arc<MultiDevice> {
        Arc::new(MultiDevice::new(devices))
    }

    fn set_slot(core: &Arc<Core>, idx: usize, role: &str, connected: bool, desired: u32) {
        let slot = core.slot_snapshot()[idx].clone();
        let mut st = slot.st.lock().unwrap();
        st.role = role.into();
        st.connected = connected;
        st.desired_rate = desired;
    }

    fn panorama_device(roles: &[(&str, &str)]) -> Arc<MultiDevice> {
        reset_settings();
        let all = [
            FakeSdr::new("fobos", "Fobos SDR A1D610000384", "fobos", 10_000_000, 10_000_000),
            FakeSdr::new("rtl0", "RTL-SDR @ 127.0.0.1:1234", "rtltcp", 3_200_000, 3_200_000),
            FakeSdr::new(
                "hackrf",
                "HackRF One 0000000000000000930464dc23671017",
                "hackrf",
                8_000_000,
                8_000_000,
            ),
            FakeSdr::new("sdrplay", "SDRplay RSP 0000000001", "sdrplay", 3_200_000, 3_200_000),
        ];
        let devices: Vec<Arc<dyn SdrDevice>> = all
            .iter()
            .map(|d| d.clone() as Arc<dyn SdrDevice>)
            .collect();
        let multi = make_multi(devices);
        for i in 0..all.len() {
            let role = roles
                .iter()
                .find(|(id, _)| *id == all[i].info().id)
                .map(|(_, r)| *r)
                .unwrap_or("both");
            let rate = all[i].sample_rate();
            set_slot(&multi.core, i, role, true, rate);
        }
        *multi.core.center.lock().unwrap() = 100_000_000;
        multi.core.layout(true);
        multi
    }

    fn slice_i64(v: &Value, key: &str) -> i64 {
        v.get(key).and_then(|x| x.as_i64()).unwrap() as i64
    }

    #[test]
    fn compute_layout_matches_python_math() {
        let widths = [9_200_000.0f64, 2_880_000.0];
        let (xs, half) = compute_layout(&widths, 0.25);
        // Total union 11.36 MHz centred on 0: both complete slices visible.
        assert!((xs[0] + 1_080_000.0).abs() < 1.0, "xs={xs:?}");
        assert!((xs[1] - 4_240_000.0).abs() < 1.0, "xs={xs:?}");
        assert!((half - 5_680_000.0).abs() < 1.0, "half={half}");
        // Odd count: widest in the middle, narrower ones on both sides,
        // then the whole group is shifted to centre the union.
        let (xs, half) = compute_layout(&[2_000_000.0, 5_000_000.0, 3_000_000.0], 0.25);
        assert!((xs[2] + 3_500_000.0).abs() < 1.0, "xs={xs:?}");
        assert!((xs[1] - 500_000.0).abs() < 1.0, "xs={xs:?}");
        assert!((xs[0] - 4_000_000.0).abs() < 1.0, "xs={xs:?}");
        assert!((half - 5_000_000.0).abs() < 1.0, "half={half}");

        // Fobos 50 MS/s (46 MHz usable) + HackRF 20 MS/s (18 MHz usable):
        // full union is 64 MHz at 0 % overlap, 59.5 MHz at 25 %.
        for (overlap, expected) in [
            (0.0, 64_000_000.0),
            (0.1, 62_200_000.0),
            (0.25, 59_500_000.0),
            (0.5, 55_000_000.0),
        ] {
            let (xs, half) = compute_layout(&[46_000_000.0, 18_000_000.0], overlap);
            assert!((2.0 * half - expected).abs() < 1.0, "overlap={overlap} half={half}");
            assert!((xs[0] - 23_000_000.0 + half).abs() < 1.0, "xs={xs:?}");
            assert!((xs[1] + 9_000_000.0 - half).abs() < 1.0, "xs={xs:?}");
            let overlap_hz = overlap * 18_000_000.0;
            assert!(
                ((xs[0] + 23_000_000.0) - (xs[1] - 9_000_000.0) - overlap_hz).abs() < 1.0,
                "xs={xs:?}"
            );
        }
    }

    #[test]
    fn stitch_psd_basic_math_and_fill() {
        let slices = vec![
            StitchSlice {
                x: -2_000_000.0,
                span: 4_000_000.0,
                usable: 3_600_000.0,
                psd: vec![-70.0; 128],
                offset_db: 0.0,
            },
            StitchSlice {
                x: 2_000_000.0,
                span: 4_000_000.0,
                usable: 3_600_000.0,
                psd: vec![-80.0; 128],
                offset_db: 10.0,
            },
        ];
        let out = stitch_psd(&slices, 4_000_000.0, 256, false);
        assert_eq!(out.len(), 256);
        // Both aligned slices are at 0 dB relative to the median -> LO..HI maps to 63.
        assert!(out.iter().all(|&b| b == 63), "out={:?}", &out[..16]);
        // A single narrow slice leaves uncovered bins filled 12 dB below the median.
        let one = vec![StitchSlice {
            x: -2_000_000.0,
            span: 2_000_000.0,
            usable: 1_800_000.0,
            psd: vec![-50.0; 64],
            offset_db: 0.0,
        }];
        let out = stitch_psd(&one, 4_000_000.0, 128, false);
        assert_eq!(out.len(), 128);
        assert!(out.iter().any(|&b| b != out[0]));
    }

    #[test]
    fn noise_density_is_independent_of_sample_rate() {
        let psd_slow = vec![-70.0f32; 1024];
        let fast_val = (-70.0 + 10.0 * (20_000_000.0f64 / 2_400_000.0).log10()) as f32;
        let fast = vec![fast_val; 1024];
        let slow = psd_noise_density_db(&psd_slow, 2_400_000.0).unwrap();
        let f = psd_noise_density_db(&fast, 20_000_000.0).unwrap();
        let expected = -70.0 - 10.0 * (2_400_000.0f64 / 1024.0).log10();
        assert!((slow - expected).abs() < 1e-4);
        assert!((f - expected).abs() < 1e-4);
    }

    #[test]
    fn panorama_slices_single_two_and_fallback() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        ensure_cfg();
        let device = panorama_device(&[
            ("fobos", "spectrum"),
            ("rtl0", "scan"),
            ("hackrf", "scan"),
            ("sdrplay", "uvd"),
        ]);
        let slices = device.core.panorama_slices();
        assert_eq!(slices.len(), 1);
        let s = &slices[0];
        assert_eq!(s["id"], "fobos");
        assert_eq!(s["name"], "Fobos SDR A1D610000384");
        assert_eq!(slice_i64(s, "center_hz"), 100_000_000);
        assert_eq!(slice_i64(s, "span_hz"), 10_000_000);
        assert_eq!(slice_i64(s, "lo_hz"), 95_000_000);
        assert_eq!(slice_i64(s, "hi_hz"), 105_000_000);

        let device = panorama_device(&[
            ("fobos", "spectrum"),
            ("rtl0", "spectrum"),
            ("hackrf", "scan"),
            ("sdrplay", "uvd"),
        ]);
        let mut slices = device.core.panorama_slices();
        slices.sort_by_key(|s| slice_i64(s, "lo_hz"));
        let ids: Vec<&str> = slices.iter().map(|s| s["id"].as_str().unwrap()).collect();
        assert_eq!(ids, vec!["fobos", "rtl0"]);
        assert_eq!(slice_i64(&slices[0], "lo_hz"), 94_320_000);
        assert_eq!(slice_i64(&slices[0], "hi_hz"), 103_520_000);
        assert_eq!(slice_i64(&slices[0], "span_hz"), 9_200_000);
        assert_eq!(slice_i64(&slices[1], "lo_hz"), 102_800_000);
        assert_eq!(slice_i64(&slices[1], "hi_hz"), 105_680_000);
        assert_eq!(slice_i64(&slices[1], "span_hz"), 2_880_000);
        assert!(slice_i64(&slices[0], "hi_hz") > slice_i64(&slices[1], "lo_hz"));
        assert_eq!(
            (2.0 * *device.core.half_span.lock().unwrap()).round() as i64,
            11_360_000
        );
        let choices = device.core.span_choices();
        assert!(!choices.is_empty());
        let span_at = |pct: f64| -> i64 {
            choices
                .iter()
                .find(|c| (c["percent"].as_f64().unwrap() - pct).abs() < 1e-6)
                .map(|c| c["span_hz"].as_i64().unwrap())
                .unwrap_or(-1)
        };
        assert_eq!(span_at(0.0), 12_080_000);
        assert_eq!(span_at(10.0), 11_792_000);
        assert_eq!(span_at(25.0), 11_360_000);
        assert_eq!(span_at(50.0), 10_640_000);

        let device = panorama_device(&[
            ("fobos", "scan"),
            ("rtl0", "scan"),
            ("hackrf", "uvd"),
            ("sdrplay", "uvd"),
        ]);
        let slices = device.core.panorama_slices();
        let ids: Vec<&str> = slices.iter().map(|s| s["id"].as_str().unwrap()).collect();
        assert_eq!(ids, vec!["fobos", "rtl0"]);
    }

    #[test]
    fn auto_gain_aligns_all_slice_noise_floors() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        ensure_cfg();
        let device = panorama_device(&[
            ("fobos", "both"),
            ("rtl0", "both"),
            ("hackrf", "both"),
            ("sdrplay", "both"),
        ]);
        let mut ready = device.core.pano_slots(true);
        ready.sort_by(|a, b| {
            let xa = a.st.lock().unwrap().x;
            let xb = b.st.lock().unwrap().x;
            xa.total_cmp(&xb)
        });
        let floors = [("rtl0", -65.0), ("fobos", -93.0), ("hackrf", -67.0), ("sdrplay", -84.0)];
        for slot in &ready {
            let id = slot.device.info().id;
            let floor = floors.iter().find(|(k, _)| *k == id).unwrap().1;
            let mut st = slot.st.lock().unwrap();
            st.psd_floor_db = Some(floor);
            st.psd_db = Some(vec![floor as f32; 1024]);
            st.psd_span_hz = st.span_hz;
            st.psd_time = Some(Instant::now());
        }
        *device.core.gain_db.lock().unwrap() = None;
        *device.core.level_offsets.lock().unwrap() = None;
        let (data, span) = device.core.stitched_bytes(&ready);
        assert_eq!(data.len(), 1024);
        assert!((span - 2.0 * *device.core.half_span.lock().unwrap()).abs() < 1e-3);
        let reference = floors
            .iter()
            .find(|(k, _)| *k == ready[0].device.info().id)
            .unwrap()
            .1;
        {
            let offsets = device.core.level_offsets.lock().unwrap().clone().unwrap();
            for slot in &ready {
                let id = slot.device.info().id;
                let floor = floors.iter().find(|(k, _)| *k == id).unwrap().1;
                let expected = reference - floor;
                let got = *offsets.get(&slot.key()).unwrap();
                assert!((got - expected).abs() < 1e-3, "{id}: {got} vs {expected}");
            }
        }
        let slices = device.core.panorama_slices();
        let sp = slices
            .iter()
            .find(|s| s["id"] == "sdrplay")
            .expect("sdrplay slice");
        assert!((sp["level_offset_db"].as_f64().unwrap() - (reference - (-84.0))).abs() < 0.11);
        assert_eq!(sp["noise_floor_db"].as_f64().unwrap(), -84.0);

        // Manual gain mode uses the same floor levelling.
        *device.core.gain_db.lock().unwrap() = Some(0.0);
        *device.core.level_offsets.lock().unwrap() = None;
        device.core.stitched_bytes(&ready);
        let offsets = device.core.level_offsets.lock().unwrap().clone().unwrap();
        for slot in &ready {
            let id = slot.device.info().id;
            let floor = floors.iter().find(|(k, _)| *k == id).unwrap().1;
            let got = *offsets.get(&slot.key()).unwrap();
            assert!((got - (reference - floor)).abs() < 1e-3);
        }
    }

    #[test]
    fn device_rate_targets_and_choices() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        ensure_cfg();
        let fobos: Arc<dyn SdrDevice> =
            FakeSdr::new("f", "Fobos SDR", "fobos", 8_000_000, 50_000_000);
        assert_eq!(device_rate_target(&fobos, Some(2_400_000.0)), 8_000_000);
        assert_eq!(device_rate_target(&fobos, Some(12_500_000.0)), 12_500_000);
        assert_eq!(device_rate_target(&fobos, Some(60_000_000.0)), 50_000_000);
        assert_eq!(
            device_rate_choices(&fobos, 8_000_000),
            vec![
                8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000, 25_000_000,
                32_000_000, 40_000_000, 50_000_000
            ]
        );
        let hackrf: Arc<dyn SdrDevice> =
            FakeSdr::new("h", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        assert_eq!(device_rate_target(&hackrf, Some(1_000_000.0)), 2_000_000);
        assert_eq!(device_rate_target(&hackrf, Some(50_000_000.0)), 20_000_000);
        let mock: Arc<dyn SdrDevice> =
            FakeSdr::new("m", "Mock", "mock", 240_000, 3_200_000);
        assert_eq!(
            device_rate_choices(&mock, 240_000),
            vec![240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000]
        );
    }

    #[tokio::test]
    async fn per_device_rates_are_saved_and_restored() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let fobos = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let hackrf = FakeSdr::new("hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let device = make_multi(vec![fobos.clone(), hackrf.clone()]);
        for slot in device.core.slot_snapshot() {
            let mut st = slot.st.lock().unwrap();
            st.connected = true;
            st.desired_rate = slot.device.sample_rate();
        }
        device.core.opened.store(true, Ordering::SeqCst);
        assert!(device.core.set_sample_rate(20_000_000).await);
        {
            let saved = config::global().receiver_settings().device_rates;
            assert_eq!(saved.get("fobos-serial"), Some(&10_000_000));
            assert_eq!(saved.get("hackrf-serial"), Some(&10_000_000));
        }
        assert!(device
            .core
            .set_device_config(Some("hackrf-serial"), None, Some(20_000_000))
            .await);
        {
            let saved = config::global().receiver_settings().device_rates;
            assert_eq!(saved.get("fobos-serial"), Some(&10_000_000));
            assert_eq!(saved.get("hackrf-serial"), Some(&20_000_000));
        }

        let fobos2 = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let hackrf2 = FakeSdr::new("hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let restored = make_multi(vec![fobos2.clone(), hackrf2.clone()]);
        for slot in restored.core.slot_snapshot() {
            slot.st.lock().unwrap().connected = true;
        }
        restored.core.apply_initial_rates().await;
        let slots = restored.core.slot_snapshot();
        assert_eq!(slots[0].st.lock().unwrap().desired_rate, 10_000_000);
        assert_eq!(slots[1].st.lock().unwrap().desired_rate, 20_000_000);
        assert_eq!(hackrf2.sample_rate(), 20_000_000);
    }

    #[tokio::test]
    async fn per_device_gain_is_saved_and_restored() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let fobos = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let hackrf = FakeSdr::new("hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let device = make_multi(vec![fobos.clone(), hackrf.clone()]);
        for slot in device.core.slot_snapshot() {
            slot.st.lock().unwrap().connected = true;
        }
        assert!(device.core.set_gain(Some(28.0)).await);
        let gains = config::global().receiver_settings().device_gains;
        assert_eq!(gains.get("fobos-serial"), Some(&Some(28.0)));
        assert_eq!(gains.get("hackrf-serial"), Some(&Some(28.0)));
        let mut patch = serde_json::Map::new();
        patch.insert(
            "device_gains".into(),
            json!({"fobos-serial": 28.0, "hackrf-serial": 31.5}),
        );
        config::global().save_receiver_settings(&patch);

        let fobos2 = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let hackrf2 = FakeSdr::new("hackrf-serial", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let restored = make_multi(vec![fobos2.clone(), hackrf2.clone()]);
        for slot in restored.core.slot_snapshot() {
            slot.st.lock().unwrap().connected = true;
        }
        restored.core.apply_saved_gains().await;
        assert_eq!(fobos2.gain_db(), Some(28.0));
        assert_eq!(hackrf2.gain_db(), Some(31.5));
        assert!(restored.core.info().gain_db.is_none());

        let mut patch = serde_json::Map::new();
        patch.insert("device_gains".into(), json!({"fobos-serial": 19.5}));
        config::global().save_receiver_settings(&patch);
        let fobos3 = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let single = make_multi(vec![fobos3.clone()]);
        single.core.slot_snapshot()[0].st.lock().unwrap().connected = true;
        single.core.apply_saved_gains().await;
        assert_eq!(fobos3.gain_db(), Some(19.5));
        assert_eq!(single.core.info().gain_db, Some(19.5));

        let mut patch = serde_json::Map::new();
        patch.insert("device_gains".into(), json!({"fobos-serial": 0.0}));
        config::global().save_receiver_settings(&patch);
        let fobos4 = FakeSdr::new("fobos-serial", "Fobos SDR", "fobos", 10_000_000, 10_000_000);
        let single_zero = make_multi(vec![fobos4.clone()]);
        single_zero.core.slot_snapshot()[0].st.lock().unwrap().connected = true;
        single_zero.core.apply_saved_gains().await;
        assert_eq!(fobos4.gain_db(), Some(0.0));
        assert_eq!(single_zero.core.info().gain_db, Some(0.0));
    }

    #[tokio::test]
    async fn empty_multi_accepts_hot_add_and_direct_rtl_probe() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let device = MultiDevice::new(Vec::new());
        assert_eq!(device.slot_count(), 0);
        device.core.closed.store(true, Ordering::SeqCst);
        let rtl = FakeSdr::new("rtlsdr0", "RTL-SDR", "rtlsdr", 2_400_000, 3_200_000);
        assert!(device.add_device(rtl.clone() as Arc<dyn SdrDevice>).await);
        assert_eq!(device.slot_ids(), vec!["rtlsdr0"]);
        // Duplicate ids are rejected.
        let dup = FakeSdr::new("rtlsdr0", "RTL-SDR", "rtlsdr", 2_400_000, 3_200_000);
        assert!(!device.add_device(dup as Arc<dyn SdrDevice>).await);

        let manager = super::super::discovery::RtlProcessManager::new();
        let empty = Arc::new(MultiDevice::new(Vec::new()));
        let watcher = super::super::discovery::AutoDiscovery::new(empty, manager.clone());
        assert_eq!(watcher.direct_rtl(), !super::super::rtlsdr::library_path().is_empty());
        let with_rtl = Arc::new(MultiDevice::new(vec![rtl as Arc<dyn SdrDevice>]));
        let watcher2 = super::super::discovery::AutoDiscovery::new(with_rtl, manager);
        assert!(watcher2.direct_rtl());
    }

    #[test]
    fn parse_rtl_endpoints_matches_python() {
        let parsed = super::super::discovery::parse_rtl_endpoints(
            "1234, 127.0.0.1:1235;10.0.0.2:2000 #comment 99999 bad",
        );
        assert_eq!(
            parsed,
            vec![
                ("127.0.0.1".to_string(), 1234),
                ("127.0.0.1".to_string(), 1235),
                ("10.0.0.2".to_string(), 2000),
            ]
        );
    }

    #[tokio::test]
    async fn compute_modes_and_listen_stream_partition() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let a = FakeSdr::new("dev-a", "dev-a", "mock", 240_000, 3_200_000);
        let b = FakeSdr::new("dev-b", "dev-b", "mock", 240_000, 3_200_000);
        let c = FakeSdr::new("dev-c", "dev-c", "mock", 240_000, 3_200_000);
        let md = make_multi(vec![
            a as Arc<dyn SdrDevice>,
            b as Arc<dyn SdrDevice>,
            c as Arc<dyn SdrDevice>,
        ]);
        set_slot(&md.core, 0, "spectrum", true, 240_000);
        set_slot(&md.core, 1, "scan", true, 240_000);
        set_slot(&md.core, 2, "both", true, 240_000);
        md.core.opened.store(true, Ordering::SeqCst);
        let slots = md.core.slot_snapshot();
        *md.core.active.lock().unwrap() = Some(slots[0].clone());
        *md.core.center.lock().unwrap() = 103_900_000;
        assert_eq!(md.core.slot_compute_mode(&slots[0]), "full");
        assert_eq!(md.core.slot_compute_mode(&slots[2]), "spectrum");
        assert_eq!(md.core.slot_compute_mode(&slots[1]), "skip");
        assert!(!md.core.listen_stream_separate());
        md.core.set_scanning(true);
        assert!(md
            .core
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, &slots[1]))
            .unwrap_or(false));
        assert!(md
            .core
            .active_slot()
            .map(|s| Arc::ptr_eq(&s, &slots[0]))
            .unwrap_or(false));
        assert!(md.core.spectrum_source_separate());
        assert!(md.core.listen_stream_separate());
        assert_eq!(md.core.slot_compute_mode(&slots[0]), "full");
        assert_eq!(md.core.slot_compute_mode(&slots[1]), "full");
        assert_eq!(md.core.slot_compute_mode(&slots[2]), "spectrum");
        let chunk = AudioChunk {
            pcm: vec![1, 0, 2, 0],
            rssi: -25.0,
            ts: 1.0,
            ..Default::default()
        };
        slots[0].enqueue(QueueItem::Chunk(chunk.clone()));
        let got = md.core.listen_read().await.unwrap().unwrap();
        assert_eq!(got.pcm, chunk.pcm);
        md.core.set_scanning(false);
        assert!(!md.core.listen_stream_separate());
        assert!(md.core.listen_read().await.unwrap().is_none());
        assert_eq!(md.core.slot_compute_mode(&slots[1]), "skip");
    }

    #[tokio::test]
    async fn extra_scan_views_and_describe_devices() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let a = FakeSdr::new("scan-a", "scan-a", "mock", 240_000, 3_200_000);
        let b = FakeSdr::new("scan-b", "scan-b", "mock", 240_000, 3_200_000);
        let c = FakeSdr::new("pano", "pano", "mock", 240_000, 3_200_000);
        let md = make_multi(vec![
            a as Arc<dyn SdrDevice>,
            b as Arc<dyn SdrDevice>,
            c as Arc<dyn SdrDevice>,
        ]);
        set_slot(&md.core, 0, "scan", true, 240_000);
        set_slot(&md.core, 1, "scan", true, 240_000);
        set_slot(&md.core, 2, "spectrum", true, 240_000);
        md.core.opened.store(true, Ordering::SeqCst);
        let slots = md.core.slot_snapshot();
        *md.core.active.lock().unwrap() = Some(slots[2].clone());
        *md.core.center.lock().unwrap() = 100_000_000;
        md.core.set_scanning(true);
        assert!(md
            .core
            .scan_active_slot()
            .map(|s| Arc::ptr_eq(&s, &slots[0]))
            .unwrap_or(false));
        let views = md.core.extra_scan_views_list();
        assert_eq!(views.len(), 1);
        assert_eq!(views[0].slot_key(), slots[1].key());
        // Register the extra scan receiver (view.open).
        md.core.register_extra_scan_slot(&slots[1], true);
        assert_eq!(md.core.slot_compute_mode(&slots[0]), "full");
        assert_eq!(md.core.slot_compute_mode(&slots[1]), "full");
        let described = md.core.describe_devices();
        let find = |id: &str| described.iter().find(|d| d["id"] == id).unwrap();
        assert_eq!(find("scan-a")["scan_active"], true);
        assert_eq!(find("scan-b")["scan_active"], true);
        assert_eq!(find("pano")["scan_active"], false);
        md.core.register_extra_scan_slot(&slots[1], false);
        assert_eq!(md.core.slot_compute_mode(&slots[1]), "skip");
        md.core.set_scanning(false);
        assert!(md.core.extra_scan_views_list().is_empty());
    }

    #[tokio::test]
    async fn panorama_frame_and_role_partition() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let a = FakeSdr::new("dev-a", "dev-a", "fobos", 8_000_000, 8_000_000);
        let b = FakeSdr::new("dev-b", "dev-b", "rtltcp", 2_400_000, 2_400_000);
        let md = make_multi(vec![a as Arc<dyn SdrDevice>, b as Arc<dyn SdrDevice>]);
        set_slot(&md.core, 0, "spectrum", true, 8_000_000);
        set_slot(&md.core, 1, "scan", true, 2_400_000);
        md.core.set_scanning(true);
        let slots = md.core.slot_snapshot();
        assert!(md.core.spectrum_source_separate());
        md.core.opened.store(true, Ordering::SeqCst);
        *md.core.center.lock().unwrap() = 103_900_000;
        *md.core.user_offset.lock().unwrap() = 0.0;
        *md.core.mode.lock().unwrap() = "wfm".into();
        *md.core.half_span.lock().unwrap() = 4_000_000.0;
        {
            let mut st0 = slots[0].st.lock().unwrap();
            st0.span_hz = 8_000_000.0;
            st0.usable_hz = 7_360_000.0;
            st0.psd_db = Some(vec![0.0; 64]);
            st0.psd_time = Some(Instant::now());
            let mut st1 = slots[1].st.lock().unwrap();
            st1.span_hz = 2_400_000.0;
            st1.usable_hz = 2_160_000.0;
            st1.psd_db = Some(vec![0.0; 64]);
            st1.psd_time = Some(Instant::now());
        }
        let frame = md.core.panorama_frame().expect("panorama frame");
        assert_eq!(frame.bins, frame.data.len());
        assert_eq!(frame.freq, 103_900_000);
        assert_eq!(frame.mode, "wfm");
        assert!((frame.span_hz - 8_000_000.0).abs() < 1.0);
        md.core.set_scanning(false);
        assert!(!md.core.spectrum_source_separate());
        // describe_devices exposes the role partition labels.
        let described = md.core.describe_devices();
        assert_eq!(described.len(), 2);
        assert_eq!(described[0]["work_role"], "spectrum");
        assert_eq!(described[1]["work_role"], "scan");
        assert_eq!(described[0]["in_panorama"], true);
        assert_eq!(described[1]["in_panorama"], false);
        assert!(!described[0]["rate_choices"].as_array().unwrap().is_empty());
    }

    #[tokio::test]
    async fn uvd_role_selection_tunes_740_and_reverts() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let first = FakeSdr::new("rx-a", "rx-a", "fake", 2_400_000, 10_000_000);
        let second = FakeSdr::new("rx-b", "rx-b", "fake", 2_400_000, 10_000_000);
        let md = make_multi(vec![first.clone(), second.clone()]);
        md.core.open().await.expect("open");
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], false);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["messages_total"], 0);

        assert!(md
            .core
            .set_device_config(Some("rx-b"), Some("uvd"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], true);
        assert_eq!(snap["scanner_id"], "rx-b");
        assert_eq!(second.sample_rate(), 2_000_000);
        assert_eq!(second.last_tuned().unwrap().0, 740_000_000);
        assert!(second.iq_enabled.load(Ordering::SeqCst));

        assert!(md
            .core
            .set_device_config(Some("rx-b"), Some("both"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], false);
        assert_eq!(snap["running"], false);
        assert_eq!(second.sample_rate(), 2_400_000);
        assert!(!second.iq_enabled.load(Ordering::SeqCst));

        // Selecting another scanner releases the previous UVD role.
        assert!(md
            .core
            .set_device_config(Some("rx-b"), Some("uvd"), None)
            .await);
        assert!(md
            .core
            .set_device_config(Some("rx-a"), Some("uvd"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["scanner_id"], "rx-a");
        let roles = md.slot_roles();
        assert_eq!(
            roles,
            vec![
                ("rx-a".to_string(), "uvd".to_string()),
                ("rx-b".to_string(), "both".to_string())
            ]
        );
        let _ = md.core.close().await;
    }

    #[tokio::test]
    async fn hardware_options_are_persisted_and_restored() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let dev = FakeSdr::new("hackrf-opt", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let md = make_multi(vec![dev.clone()]);
        for slot in md.core.slot_snapshot() {
            slot.st.lock().unwrap().connected = true;
        }
        md.core.opened.store(true, Ordering::SeqCst);
        assert!(md
            .core
            .set_device_option(Some("hackrf-opt"), "bias_tee", &json!(true))
            .await);
        assert!(md
            .core
            .set_device_option(Some("hackrf-opt"), "baseband_filter_hz", &json!(10_000_000))
            .await);
        let saved = config::global().receiver_settings().device_options;
        let entry = saved.get("hackrf-opt").cloned().unwrap();
        assert_eq!(entry["bias_tee"], true);
        assert_eq!(entry["baseband_filter_hz"], 10_000_000);
        let desc = md.core.describe_devices();
        assert_eq!(desc[0]["bias_tee"], true);
        assert_eq!(desc[0]["baseband_filter_hz"], 10_000_000);
        assert!(desc[0]["baseband_filter_choices"].as_array().unwrap().len() >= 2);

        let dev2 = FakeSdr::new("hackrf-opt", "HackRF One", "hackrf", 8_000_000, 20_000_000);
        let md2 = make_multi(vec![dev2.clone()]);
        for slot in md2.core.slot_snapshot() {
            slot.st.lock().unwrap().connected = true;
        }
        md2.core.apply_saved_gains().await;
        let desc2 = md2.core.describe_devices();
        assert_eq!(desc2[0]["bias_tee"], true);
        assert_eq!(desc2[0]["baseband_filter_hz"], 10_000_000);
        assert!(md2
            .core
            .set_device_option(Some("hackrf-opt"), "baseband_filter_hz", &Value::Null)
            .await);
        assert!(config::global()
            .receiver_settings()
            .device_options
            .get("hackrf-opt")
            .unwrap()
            .get("baseband_filter_hz")
            .unwrap()
            .is_null());
        let _ = md.core.close().await;
        let _ = md2.core.close().await;
    }

    #[tokio::test]
    async fn set_overlap_updates_layout_and_span_choices() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let md = panorama_device(&[
            ("fobos", "both"),
            ("rtl0", "both"),
            ("hackrf", "scan"),
            ("sdrplay", "scan"),
        ]);
        md.core.opened.store(true, Ordering::SeqCst);
        md.core.layout(false);
        let before = md.core.info().sample_rate;
        assert_eq!(before, 11_360_000);
        assert!(md.core.set_overlap(0.0).await);
        assert_eq!(md.core.info().sample_rate, 12_080_000);
        assert!(!md.core.set_overlap(60.0).await);
        assert_eq!(config::global().multi_overlap_fraction(), 0.0);
        let _ = md.core.set_overlap(25.0).await;
        // Restore default for later tests (same locked group).
        assert_eq!(md.core.info().sample_rate, 11_360_000);
    }

    fn uvd_cu8_buffer(n_samples: usize, pulses: &[usize]) -> Vec<u8> {
        let mut out = vec![0u8; n_samples * 2];
        for pair in out.chunks_exact_mut(2) {
            pair[0] = 127;
            pair[1] = 127;
        }
        for &idx in pulses {
            out[idx * 2] = 220;
            out[idx * 2 + 1] = 220;
        }
        out
    }

    fn uvd_message_pulses(kind: u8, data: u32, start: usize) -> Vec<usize> {
        const T1: [usize; 4] = [28, 45, 61, 85];
        const T2: [usize; 4] = [22, 50, 66, 82];
        const T3: [usize; 4] = [36, 56, 80, 88];
        let timing: &[usize] = match kind {
            crate::uvd::TYPE_ZK1 => &T1,
            crate::uvd::TYPE_ZK2 => &T2,
            crate::uvd::TYPE_ZK3 => &T3,
            _ => panic!("unknown UVD kind"),
        };
        let mut pulses = vec![start];
        pulses.extend(timing.iter().map(|off| start + off));
        let last_pulse = start + timing[timing.len() - 1];
        for bit in 0..20usize {
            if (data >> bit) & 1 != 0 {
                pulses.push(last_pulse + 8 + bit * 16);
                pulses.push(last_pulse + 8 + bit * 16 + 320);
            }
        }
        pulses
    }

    #[tokio::test]
    async fn uvd_role_decodes_synthetic_chunks_and_publishes() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let first = FakeSdr::new("rx-a", "rx-a", "fake", 2_400_000, 10_000_000);
        let second = FakeSdr::new("rx-b", "rx-b", "fake", 2_400_000, 10_000_000);
        let md = make_multi(vec![first.clone(), second.clone()]);
        let published: Arc<Mutex<Vec<Value>>> = Arc::new(Mutex::new(Vec::new()));
        let sink = published.clone();
        md.set_uvd_publisher(move |payload| {
            sink.lock().unwrap_or_else(|e| e.into_inner()).push(payload);
        });
        md.core.open().await.expect("open");
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], false);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["status"], "Сканер не вибраний");
        assert_eq!(snap["scanner_id"], Value::Null);
        assert_eq!(snap["scanner_name"], Value::Null);
        assert_eq!(snap["freq_hz"], 740_000_000u64);
        assert_eq!(snap["sample_rate"], 0);
        assert_eq!(snap["messages_total"], 0);
        assert!(snap["messages"].as_array().unwrap().is_empty());
        assert_eq!(snap["last_message_ts"], Value::Null);

        assert!(md
            .core
            .set_device_config(Some("rx-b"), Some("uvd"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], true);
        assert_eq!(snap["status"], "Очікування IQ на 740 МГц");
        assert_eq!(snap["scanner_id"], "rx-b");
        assert_eq!(snap["scanner_name"], "rx-b");
        assert_eq!(snap["freq_hz"], 740_000_000u64);
        assert_eq!(snap["sample_rate"], 2_000_000);
        assert_eq!(snap["messages_total"], 0);
        assert!(snap["messages"].as_array().unwrap().is_empty());
        assert_eq!(snap["last_message_ts"], Value::Null);
        assert_eq!(second.sample_rate(), 2_000_000);
        assert_eq!(
            second.last_tuned(),
            Some((740_000_000u64, "nfm".to_string()))
        );
        assert!(second.iq_enabled.load(Ordering::SeqCst));

        // The UVD receiver is excluded from the panorama and scanning paths.
        let described = md.core.describe_devices();
        let rb = described.iter().find(|d| d["id"] == "rx-b").unwrap();
        assert_eq!(rb["work_role"], "uvd");
        assert_eq!(rb["role"], "uvd");
        assert_eq!(rb["in_panorama"], false);
        assert_eq!(rb["center_hz"], 740_000_000u64);
        let ra = described.iter().find(|d| d["id"] == "rx-a").unwrap();
        assert_eq!(ra["in_panorama"], true);
        let slots = md.core.slot_snapshot();
        let rb_slot = slots.iter().find(|s| s.device.info().id == "rx-b").unwrap();
        assert_eq!(md.core.slot_compute_mode(rb_slot), "skip");
        assert!(!md
            .core
            .pano_slots(true)
            .iter()
            .any(|s| Arc::ptr_eq(s, rb_slot)));

        let zk3 = 0x088 | (0x125 << 10);
        let raw = uvd_cu8_buffer(
            4000,
            &uvd_message_pulses(crate::uvd::TYPE_ZK3, zk3, 50),
        );
        second.push_iq(raw);
        let mut decoded = Value::Null;
        for _ in 0..100 {
            tokio::time::sleep(Duration::from_millis(10)).await;
            let s = md.core.uvd_snapshot();
            if s["messages_total"].as_u64().unwrap_or(0) >= 1 {
                decoded = s;
                break;
            }
        }
        assert!(decoded.is_object(), "UVD message not decoded in time");
        assert_eq!(decoded["selected"], true);
        assert_eq!(decoded["running"], true);
        assert_eq!(decoded["scanner_id"], "rx-b");
        assert_eq!(decoded["scanner_name"], "rx-b");
        assert_eq!(decoded["sample_rate"], 2_000_000);
        assert_eq!(decoded["messages_total"], 1);
        assert_eq!(decoded["status"], "Декодування 740 МГц");
        let msgs = decoded["messages"].as_array().unwrap();
        assert_eq!(msgs.len(), 1);
        assert_eq!(msgs[0]["id"], 1);
        assert_eq!(msgs[0]["type"], "ZK3");
        assert_eq!(msgs[0]["raw"], "*03049488;");
        assert_eq!(msgs[0]["data"], "49488");
        assert_eq!(msgs[0]["details"], "Швидкість: 880 км/год · Курс: 125°");
        assert_eq!(msgs[0]["speed_kmh"], 880);
        assert_eq!(msgs[0]["angle_deg"], 125);
        assert_eq!(decoded["last_message_ts"], msgs[0]["ts"]);

        // The publisher eventually emits {"type": "uvd", "uvd": snapshot}.
        let mut published_snap: Option<Value> = None;
        for _ in 0..200 {
            {
                let list = published.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(p) = list.iter().find(|p| {
                    p["type"] == "uvd"
                        && p["uvd"]["messages_total"].as_u64().unwrap_or(0) == 1
                }) {
                    published_snap = Some(p.clone());
                    break;
                }
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        let pub_val = published_snap.expect("uvd update published");
        assert_eq!(pub_val["uvd"]["selected"], true);
        assert_eq!(pub_val["uvd"]["scanner_id"], "rx-b");
        assert_eq!(pub_val["uvd"]["messages_total"], 1);
        assert_eq!(pub_val["uvd"]["messages"][0]["type"], "ZK3");
        assert_eq!(pub_val["uvd"]["messages"][0]["speed_kmh"], 880);

        // Leaving the UVD role restores the previous rate, disables IQ and
        // clears the decoder state.
        assert!(md
            .core
            .set_device_config(Some("rx-b"), Some("both"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], false);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["status"], "Сканер не вибраний");
        assert_eq!(snap["scanner_id"], Value::Null);
        assert_eq!(snap["scanner_name"], Value::Null);
        assert_eq!(snap["sample_rate"], 0);
        assert_eq!(snap["messages_total"], 0);
        assert!(snap["messages"].as_array().unwrap().is_empty());
        assert_eq!(snap["last_message_ts"], Value::Null);
        assert_eq!(second.sample_rate(), 2_400_000);
        assert!(!second.iq_enabled.load(Ordering::SeqCst));

        // Switching the UVD role to the other receiver selects it instead.
        assert!(md
            .core
            .set_device_config(Some("rx-a"), Some("uvd"), None)
            .await);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["scanner_id"], "rx-a");
        assert_eq!(snap["messages_total"], 0);
        assert_eq!(
            md.slot_roles(),
            vec![
                ("rx-a".to_string(), "uvd".to_string()),
                ("rx-b".to_string(), "both".to_string())
            ]
        );

        md.core.close().await;
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["status"], "Сканер не підключений");
        assert_eq!(snap["scanner_id"], "rx-a");
    }

    #[tokio::test]
    async fn uvd_snapshot_fields_when_selected_but_disconnected() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let mut patch = serde_json::Map::new();
        patch.insert("device_roles".into(), json!({"rx-a": "uvd"}));
        config::global().save_receiver_settings(&patch);
        let first = FakeSdr::new("rx-a", "rx-a", "fake", 2_400_000, 10_000_000);
        let md = make_multi(vec![first.clone()]);
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["status"], "Сканер не підключений");
        assert_eq!(snap["scanner_id"], "rx-a");
        assert_eq!(snap["scanner_name"], "rx-a");
        assert_eq!(snap["freq_hz"], 740_000_000u64);
        assert_eq!(snap["sample_rate"], 2_400_000);
        assert_eq!(snap["messages_total"], 0);
        assert!(snap["messages"].as_array().unwrap().is_empty());
        assert_eq!(snap["last_message_ts"], Value::Null);
        md.core.close().await;
    }

    #[tokio::test]
    async fn uvd_preconfigured_role_opens_pump_and_fobos_decimates() {
        let _g = TEST_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        reset_settings();
        let mut patch = serde_json::Map::new();
        patch.insert("device_roles".into(), json!({"fobos-uvd": "uvd"}));
        config::global().save_receiver_settings(&patch);
        let fobos = FakeSdr::new("fobos-uvd", "Fobos UVD", "fobos", 8_000_000, 8_000_000);
        let other = FakeSdr::new("rx-other", "rx-other", "fake", 2_400_000, 10_000_000);
        let md = make_multi(vec![fobos.clone(), other.clone()]);
        md.core.open().await.expect("open");
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], true);
        assert_eq!(snap["status"], "Очікування IQ на 740 МГц");
        assert_eq!(snap["scanner_id"], "fobos-uvd");
        assert_eq!(snap["scanner_name"], "Fobos UVD");
        assert_eq!(snap["freq_hz"], 740_000_000u64);
        assert_eq!(snap["sample_rate"], 8_000_000);
        assert_eq!(fobos.sample_rate(), 8_000_000);
        assert_eq!(
            fobos.last_tuned(),
            Some((740_000_000u64, "nfm".to_string()))
        );
        assert!(fobos.iq_enabled.load(Ordering::SeqCst));
        let described = md.core.describe_devices();
        let f = described.iter().find(|d| d["id"] == "fobos-uvd").unwrap();
        assert_eq!(f["work_role"], "uvd");
        assert_eq!(f["in_panorama"], false);
        assert_eq!(f["center_hz"], 740_000_000u64);
        let o = described.iter().find(|d| d["id"] == "rx-other").unwrap();
        assert_eq!(o["in_panorama"], true);

        let zk2 = (0x6 << 16) | 0x0456;
        let base = uvd_cu8_buffer(1400, &uvd_message_pulses(crate::uvd::TYPE_ZK2, zk2, 100));
        let mut wide = Vec::with_capacity(base.len() * 4);
        for pair in base.chunks_exact(2) {
            for _ in 0..4 {
                wide.extend_from_slice(pair);
            }
        }
        fobos.push_iq(wide);
        let mut decoded = Value::Null;
        // Generous timeout: under a full parallel `cargo test` run the async
        // runtime can be busy and the first decoded UVD frame may arrive well
        // after the nominal 100 ms processing time.
        for _ in 0..500 {
            tokio::time::sleep(Duration::from_millis(10)).await;
            let s = md.core.uvd_snapshot();
            if s["messages_total"].as_u64().unwrap_or(0) >= 1 {
                decoded = s;
                break;
            }
        }
        assert!(decoded.is_object(), "fobos UVD message not decoded");
        assert_eq!(decoded["scanner_id"], "fobos-uvd");
        assert_eq!(decoded["sample_rate"], 8_000_000);
        assert_eq!(decoded["messages_total"], 1);
        assert_eq!(decoded["status"], "Декодування 740 МГц");
        let m = &decoded["messages"][0];
        assert_eq!(m["id"], 1);
        assert_eq!(m["type"], "ZK2");
        assert_eq!(m["raw"], "*02060456;");
        assert_eq!(m["data"], "60456");
        assert_eq!(
            m["details"],
            "Висота: 4560 м (відн.) · Паливо: 30%"
        );
        assert_eq!(m["altitude_m"], 4560);
        assert_eq!(m["altitude_type"], "relative");
        assert_eq!(m["fuel_percent"], 30);
        assert_eq!(decoded["last_message_ts"], m["ts"]);

        md.core.close().await;
        let snap = md.core.uvd_snapshot();
        assert_eq!(snap["selected"], true);
        assert_eq!(snap["running"], false);
        assert_eq!(snap["status"], "Сканер не підключений");
        assert_eq!(snap["scanner_id"], "fobos-uvd");
    }
}

