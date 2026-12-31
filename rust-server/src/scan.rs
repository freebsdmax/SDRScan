// SPDX-License-Identifier: GPL-3.0-or-later
//! The scanning engine (port of scan.py): walks the profile, measures the noise
//! level, records signals that break the squelch, streams audio to clients and
//! runs manual listening. It runs even with zero clients (shadow mode).
use crate::analysis::{self, AudioWindow};
use crate::config::{self, AUDIO_SR};
use crate::decoder::{find_dsd_fme, BoxFutureBool, DsdFmeDecoder, GetFreqCallback, TuneCallback};
use crate::hub::{compact_json, Hub};
use crate::iq::{self, IqError, IqRecorder, IqRecorderOptions};
use crate::models::{new_id, valid_mode, RecordingInfo, ScanProfile};
use crate::recorder::WavWriter;
use crate::storage::Storage;
use crate::tuners::base::{
    default_bandwidth, is_digital, AudioChunk, SdrDevice, SPECTRUM_HI_DB, SPECTRUM_LO_DB,
};
use crate::wideband;
use base64::Engine as _;
use chrono::{DateTime, Datelike, Local, Timelike, Utc};
use rand::Rng;
use serde_json::{json, Value};
use std::collections::{HashMap, VecDeque};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex as StdMutex, RwLock};
use std::time::{Duration, Instant};
use tokio::sync::Mutex;

pub type ScanItem = (u64, String, Option<String>);

/// Minimum gap between activity-triggered `state` broadcasts (candidate or
/// recording appeared/changed/ended). Keeps the existing periodic cadence
/// while making sure the UI learns about candidates/recordings promptly.
pub(crate) const ACTIVITY_EMIT_MIN_INTERVAL: Duration = Duration::from_millis(150);

/// Hysteresis below `squelch_db` for keeping an already confirmed recording
/// open (the audio classifier only gates STARTING a channel; `hang_ms` still
/// closes the file after the signal really disappears).
const RECORD_HOLD_HYSTERESIS_DB: f64 = 2.0;
/// Minimum gate-evaluated audio before trusting the signal share in the
/// sequential measurement window (guards against a short false voice burst).
const SEQUENTIAL_EVIDENCE_S: f64 = 0.25;

/// Which tuning tile / pass the scanner is currently working on.
#[derive(Clone, Debug, PartialEq)]
pub struct ScanTileInfo {
    /// Current LO / center frequency the receiver is tuned to.
    pub center_hz: u64,
    /// Receiver sample-rate span (width shown by the waterfall).
    pub span_hz: f64,
    /// Actual frequency window searched/observed in this tile.
    pub low_hz: f64,
    pub high_hz: f64,
    /// True for a `band_search` full-span pass.
    pub band_search: bool,
    /// Configured profile frequency for band_search / legacy single-channel
    /// steps, null for normal wideband tiles.
    pub entry_freq: Option<u64>,
    pub name: Option<String>,
    pub mode: String,
}

impl ScanTileInfo {
    pub fn to_json(&self) -> Value {
        json!({
            "center_hz": self.center_hz,
            "span_hz": self.span_hz,
            "low_hz": self.low_hz,
            "high_hz": self.high_hz,
            "band_search": self.band_search,
            "entry_freq": self.entry_freq,
            "name": self.name,
            "mode": self.mode,
        })
    }
}

/// One wideband virtual channel that is currently verifying a candidate or
/// recording right now.
#[derive(Clone, Debug, PartialEq)]
pub struct ActiveChannelInfo {
    pub freq: u64,
    pub mode: String,
    pub name: Option<String>,
    /// "candidate" (being verified) or "recording" (signal_start sent).
    pub state: String,
    /// Demodulated-block SNR (updated every block once a block was fed).
    pub snr: Option<f64>,
    /// Spectral selection SNR that picked this candidate (None for legacy
    /// non-peak wideband batches where no spectral prefilter was used).
    pub spectral_snr: Option<f64>,
    pub band_search: bool,
    /// "profile" for profile points, "peak" for arbitrary band_search peaks.
    pub kind: String,
    /// Last voice/noise-gate verdict for this channel.
    pub gate_kind: String,
    /// Candidate evidence accumulated so far (audio milliseconds).
    pub signal_ms: u64,
    pub eval_ms: u64,
    pub share_pct: Option<f64>,
    /// Why the candidate was rejected (only set on a rejected channel).
    pub reject_reason: Option<String>,
}

impl ActiveChannelInfo {
    pub fn to_json(&self) -> Value {
        json!({
            "freq": self.freq,
            "mode": self.mode,
            "name": self.name,
            "state": self.state,
            "snr": self.snr,
            "spectral_snr": self.spectral_snr,
            "band_search": self.band_search,
            "kind": self.kind,
            "gate_kind": self.gate_kind,
            "signal_ms": self.signal_ms,
            "eval_ms": self.eval_ms,
            "share_pct": self.share_pct,
            "reject_reason": self.reject_reason,
        })
    }
}

type ActiveSignature = Vec<(u64, String, Option<String>, String, bool, String)>;

fn active_signature(list: &[ActiveChannelInfo]) -> ActiveSignature {
    let mut sig: ActiveSignature = list
        .iter()
        .map(|c| {
            (
                c.freq,
                c.mode.clone(),
                c.name.clone(),
                c.state.clone(),
                c.band_search,
                c.kind.clone(),
            )
        })
        .collect();
    sig.sort();
    sig
}

/// Snapshot-visible scanner activity. Kept in its own short-held std mutex
/// (never held across an await or while locking `inner`) so `snapshot()` can
/// read it cheaply from any task.
#[derive(Default)]
struct Activity {
    scan_tile: Option<ScanTileInfo>,
    active_channels: Vec<ActiveChannelInfo>,
    last_emit: Option<Instant>,
}

/// Clears `scan_tile` + `active_channels` on every exit path of a tile/pass
/// or legacy channel step, including early `?` returns and errors.
pub(crate) struct ActivityGuard {
    engine: Arc<Engine>,
}

impl ActivityGuard {
    pub(crate) fn new(engine: &Arc<Engine>) -> Self {
        Self {
            engine: engine.clone(),
        }
    }

    /// Clear immediately (the normal path calls this before the final
    /// `emit_state`). Drop still runs and is idempotent.
    pub(crate) fn clear(self) {
        self.engine.clear_activity();
    }
}

impl Drop for ActivityGuard {
    fn drop(&mut self) {
        self.engine.clear_activity();
    }
}

/// The engine recursively spawns shard-worker engines, which makes the
/// compiler's auto-trait check for `Engine::run`'s future cyclic.  All state
/// held across awaits is Send; this wrapper only breaks the type-check cycle.
struct AssertSend<F>(F);

unsafe impl<F> Send for AssertSend<F> {}

impl<F: std::future::Future + Unpin> std::future::Future for AssertSend<F> {
    type Output = F::Output;

    fn poll(
        self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<Self::Output> {
        std::pin::Pin::new(&mut self.get_mut().0).poll(cx)
    }
}

fn round1(x: f64) -> f64 {
    (x * 10.0).round() / 10.0
}

/// Assign whole profile entries to scanner receivers (port of
/// `_allocate_scan_shards`).
pub fn allocate_scan_shards(
    ranges: Vec<Vec<ScanItem>>,
    freqs: Vec<Vec<ScanItem>>,
    max_scanners: usize,
) -> Vec<Vec<ScanItem>> {
    let count = max_scanners.max(1);
    let mut shards: Vec<Vec<ScanItem>> = vec![Vec::new(); count];
    let mut loads: Vec<usize> = vec![0; count];
    let mut busy = 0usize;
    if !ranges.is_empty() {
        if ranges.len() <= count {
            for (idx, group) in ranges.iter().enumerate() {
                let len = group.len();
                shards[idx].extend(group.iter().cloned());
                loads[idx] += len;
            }
            busy = ranges.len();
        } else {
            let mut sorted: Vec<&Vec<ScanItem>> = ranges.iter().collect();
            sorted.sort_by(|a, b| b.len().cmp(&a.len()));
            for group in sorted {
                let mut target = 0usize;
                for idx in 1..count {
                    if loads[idx] < loads[target] {
                        target = idx;
                    }
                }
                let len = group.len();
                shards[target].extend(group.iter().cloned());
                loads[target] += len;
            }
            busy = count;
        }
    }
    if !freqs.is_empty() {
        let targets: Vec<usize> = if busy < count {
            (busy..count).collect()
        } else {
            (0..count).collect()
        };
        let mut sorted: Vec<&Vec<ScanItem>> = freqs.iter().collect();
        sorted.sort_by(|a, b| b.len().cmp(&a.len()));
        for group in sorted {
            let mut target = targets[0];
            for &idx in &targets[1..] {
                if loads[idx] < loads[target] {
                    target = idx;
                }
            }
            let len = group.len();
            shards[target].extend(group.iter().cloned());
            loads[target] += len;
        }
    }
    shards
}

/// Live IQ recorder with a dedicated disk-writer thread. The async pump only
/// pushes copied chunks into a bounded queue, so disk stalls never block the
/// receiver loop / B200 UHD bridge (which would cause UHD overflow drops).
struct IqSink {
    rec: Arc<StdMutex<IqRecorder>>,
    tx: Option<std::sync::mpsc::SyncSender<Vec<u8>>>,
    handle: Option<std::thread::JoinHandle<()>>,
    device_id: String,
    device_name: String,
    path_name: String,
    dropped: AtomicU64,
}

impl IqSink {
    fn spawn(rec: IqRecorder, queue_cap: usize) -> Self {
        let device_id = rec.device_id.clone();
        let device_name = rec.device_name.clone();
        let path_name = rec
            .path
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        let rec = Arc::new(StdMutex::new(rec));
        let (tx, rx) = std::sync::mpsc::sync_channel::<Vec<u8>>(queue_cap.max(1));
        let rec_writer = rec.clone();
        let handle = std::thread::Builder::new()
            .name("sdrscan-iq-writer".into())
            .spawn(move || {
                while let Ok(buf) = rx.recv() {
                    let mut guard = rec_writer.lock().unwrap_or_else(|e| e.into_inner());
                    guard.write(&buf);
                }
            })
            .ok();
        Self {
            rec,
            tx: Some(tx),
            handle,
            device_id,
            device_name,
            path_name,
            dropped: AtomicU64::new(0),
        }
    }

    fn push(&self, raw: &[u8]) -> bool {
        if raw.is_empty() {
            return true;
        }
        let Some(tx) = self.tx.as_ref() else {
            return false;
        };
        match tx.try_send(raw.to_vec()) {
            Ok(()) => true,
            Err(std::sync::mpsc::TrySendError::Full(_)) => {
                self.dropped.fetch_add(1, Ordering::Relaxed);
                false
            }
            Err(std::sync::mpsc::TrySendError::Disconnected(_)) => false,
        }
    }

    fn status(&self) -> Value {
        self.rec
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .status()
    }

    fn error(&self) -> Option<String> {
        self.rec
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .error()
            .map(|s| s.to_string())
    }

    fn finish(mut self) -> Option<Value> {
        self.tx.take();
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
        let drops = self.dropped.load(Ordering::Relaxed);
        if drops > 0 {
            eprintln!(
                "[iq] {}: writer queue overflow, dropped {} chunk(s) — disk too slow?",
                self.path_name, drops
            );
        }
        self.rec
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .stop()
    }
}

struct Inner {
    state: String,
    current_freq: u64,
    current_mode: String,
    rssi: f64,
    snr: f64,
    noise_floor: f64,
    task_running: bool,
    opened: bool,
    floor_init: bool,
    pre: VecDeque<(f64, Vec<u8>, f64)>,
    gate: AudioWindow,
    manual_record: bool,
    manual_wav: Option<WavWriter>,
    manual_info: Option<RecordingInfo>,
    manual_path: Option<PathBuf>,
    manual_bytes: u64,
    spectrum_bins: usize,
    bandwidth_hz: Option<u32>,
    bandwidth_by_mode: HashMap<String, u32>,
    spectrum_avg: u32,
    spectrum_flatten: bool,
    spectrum_fps: String,
    filter_window: String,
    filter_order: i64,
    filter_audio: bool,
    saved_sample_rate: u32,
    sample_rate_applied: bool,
    lo_freq: u64,
    offset_hz: i64,
    listen_started_at: f64,
    stop: bool,
    reload: bool,
    scan_paused: bool,
    manual: Option<(u64, String)>,
    gain_save_gen: u64,
    tune_save_gen: u64,
    decoder: Option<Arc<DsdFmeDecoder>>,
    decoder_key: Option<(String, bool)>,
    decoder_checked: bool,
    decoder_available: bool,
    decoder_warned: Vec<String>,
    listen_active: bool,
    spectrum_fps_min_interval: f64,
    plan_override: Option<Vec<ScanItem>>,
    worker: bool,
    pano_loop_active: bool,
    last_pano_emit: Option<Instant>,
    iq_recorders: Vec<IqSink>,
    iq_record_seconds: Option<f64>,
    iq_record_started: Option<Instant>,
    iq_uses_tap: bool,
}

pub struct Engine {
    pub device: Arc<dyn SdrDevice>,
    pub storage: Arc<Storage>,
    pub hub: Arc<Hub>,
    pub profile: RwLock<ScanProfile>,
    inner: Mutex<Inner>,
    started: AtomicBool,
    task: StdMutex<Option<tokio::task::JoinHandle<()>>>,
    iq_pump: StdMutex<Option<tokio::task::JoinHandle<()>>>,
    /// Synchronous mirror of `Inner.current_freq` for the decoder's RIGCTL
    /// `f` query (the decoder callback cannot await the async engine lock).
    freq_cache: AtomicU64,
    /// Current tile/pass and live wideband candidate/recording channels.
    activity: StdMutex<Activity>,
}

impl Engine {
    pub fn new(device: Arc<dyn SdrDevice>, storage: Arc<Storage>, hub: Arc<Hub>) -> Arc<Self> {
        let cfg = config::global();
        let saved = cfg.receiver_settings();
        let mut bandwidth_by_mode = saved.bandwidth_by_mode.clone();
        if bandwidth_by_mode.is_empty() {
            bandwidth_by_mode = HashMap::new();
        }
        device.set_spectrum_fps(&saved.spectrum_fps);
        device.set_channel_filter(Some(&saved.filter_window), Some(saved.filter_order), Some(saved.filter_audio));
        let hub_for_uvd = hub.clone();
        device.set_uvd_publisher(Arc::new(move |payload: Value| {
            hub_for_uvd.publish_json(&payload);
        }));
        let inner = Inner {
            state: "idle".into(),
            current_freq: 0,
            current_mode: "nfm".into(),
            rssi: -100.0,
            snr: 0.0,
            noise_floor: -80.0,
            task_running: false,
            opened: false,
            floor_init: false,
            pre: VecDeque::with_capacity(30),
            gate: AudioWindow::new(AUDIO_SR),
            manual_record: false,
            manual_wav: None,
            manual_info: None,
            manual_path: None,
            manual_bytes: 0,
            spectrum_bins: saved.fft,
            bandwidth_hz: None,
            bandwidth_by_mode,
            spectrum_avg: saved.avg as u32,
            spectrum_flatten: saved.flatten,
            spectrum_fps: config::normalize_spectrum_fps(Some(&json!(saved.spectrum_fps))),
            filter_window: saved.filter_window,
            filter_order: saved.filter_order,
            filter_audio: saved.filter_audio,
            saved_sample_rate: saved.sample_rate,
            sample_rate_applied: false,
            lo_freq: 0,
            offset_hz: 0,
            listen_started_at: 0.0,
            stop: false,
            reload: false,
            scan_paused: false,
            manual: None,
            gain_save_gen: 0,
            tune_save_gen: 0,
            decoder: None,
            decoder_key: None,
            decoder_checked: false,
            decoder_available: false,
            decoder_warned: Vec::new(),
            listen_active: false,
            spectrum_fps_min_interval: 0.0,
            plan_override: None,
            worker: false,
            pano_loop_active: false,
            last_pano_emit: None,
            iq_recorders: Vec::new(),
            iq_record_seconds: None,
            iq_record_started: None,
            iq_uses_tap: false,
        };
        Arc::new(Self {
            device,
            storage,
            hub,
            profile: RwLock::new(ScanProfile::default()),
            inner: Mutex::new(inner),
            started: AtomicBool::new(false),
            task: StdMutex::new(None),
            iq_pump: StdMutex::new(None),
            freq_cache: AtomicU64::new(0),
            activity: StdMutex::new(Activity::default()),
        })
    }

    pub fn profile(&self) -> ScanProfile {
        self.profile.read().unwrap().clone()
    }

    // -- hooks used by the wideband scanner (wideband.rs) -------------------
    /// True when the loop must stop/restart (Stop, profile reload, manual tune).
    pub(crate) async fn abort_flag(&self) -> bool {
        let inner = self.inner.lock().await;
        inner.stop || inner.reload || inner.manual.is_some()
    }

    pub(crate) async fn run_state(&self) -> String {
        self.inner.lock().await.state.clone()
    }

    /// Set the public engine state; returns true when it changed.
    pub(crate) async fn set_run_state(&self, state: &str) -> bool {
        let mut inner = self.inner.lock().await;
        if inner.state == state {
            false
        } else {
            inner.state = state.to_string();
            true
        }
    }

    pub(crate) async fn current_mode_name(&self) -> String {
        self.inner.lock().await.current_mode.clone()
    }

    /// Saved channel bandwidth for a mode, or the built-in default.
    pub(crate) async fn mode_bandwidth_hz(&self, mode: &str) -> u32 {
        let inner = self.inner.lock().await;
        inner
            .bandwidth_by_mode
            .get(mode)
            .copied()
            .unwrap_or_else(|| default_bandwidth(mode))
    }

    pub(crate) async fn channel_filter_settings(&self) -> (String, i64, bool) {
        let inner = self.inner.lock().await;
        (inner.filter_window.clone(), inner.filter_order, inner.filter_audio)
    }

    /// Apply the wideband tile centre/mode to the engine + receiver filter.
    pub(crate) async fn begin_wideband_tile(&self, center: u64, mode: &str) {
        let mut inner = self.inner.lock().await;
        inner.current_mode = mode.to_string();
        inner.current_freq = center;
        self.freq_cache.store(center, Ordering::Relaxed);
        inner.lo_freq = center;
        inner.offset_hz = 0;
        self.apply_mode_bandwidth(&mut inner, mode);
    }

    // -- tile / candidate activity (read by snapshot) -----------------------
    /// Lock the tiny activity mutex; it is never held across an await.
    fn activity_lock(&self) -> std::sync::MutexGuard<'_, Activity> {
        self.activity.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub(crate) fn set_scan_tile(&self, tile: ScanTileInfo) {
        self.activity_lock().scan_tile = Some(tile);
    }

    /// Clear the current tile and every active candidate/recording entry.
    pub(crate) fn clear_activity(&self) {
        let mut a = self.activity_lock();
        a.scan_tile = None;
        a.active_channels.clear();
    }

    fn activity_snapshot(&self) -> (Option<ScanTileInfo>, Vec<ActiveChannelInfo>) {
        let a = self.activity_lock();
        (a.scan_tile.clone(), a.active_channels.clone())
    }

    /// Replace the live wideband candidate/recording list. Returns true when
    /// the visible set changed (frequency/mode/name/state/kind), false for
    /// SNR-only refreshes so `state` broadcasts are not spammed.
    pub(crate) fn update_active_channels(&self, channels: Vec<ActiveChannelInfo>) -> bool {
        let mut next = channels;
        next.sort_by(|a, b| {
            a.freq
                .cmp(&b.freq)
                .then_with(|| a.mode.cmp(&b.mode))
                .then_with(|| a.state.cmp(&b.state))
        });
        let mut a = self.activity_lock();
        let changed = active_signature(&a.active_channels) != active_signature(&next);
        a.active_channels = next;
        changed
    }

    /// True when an activity-triggered `state` broadcast is allowed now.
    pub(crate) fn activity_emit_due(&self, min_interval: Duration) -> bool {
        let a = self.activity_lock();
        match a.last_emit {
            Some(t) => Instant::now().saturating_duration_since(t) >= min_interval,
            None => true,
        }
    }

    pub async fn emit_state(&self) {
        if self.inner.lock().await.worker {
            return;
        }
        let snap = self.snapshot().await;
        let mut v = json!({"type": "state"});
        if let (Some(obj), Some(s)) = (v.as_object_mut(), snap.as_object()) {
            for (k, val) in s {
                obj.insert(k.clone(), val.clone());
            }
        }
        self.hub.publish_json(&v);
        self.activity_lock().last_emit = Some(Instant::now());
    }

    // -- control ------------------------------------------------------------
    pub async fn start(self: &Arc<Self>, clear_manual: bool) {
        let mut inner = self.inner.lock().await;
        let was_paused = inner.scan_paused;
        inner.scan_paused = false;
        if clear_manual {
            inner.manual = None;
            inner.tune_save_gen += 1;
            config::global().clear_last_tune();
        }
        if inner.task_running {
            if was_paused {
                inner.reload = true;
            }
            return;
        }
        inner.stop = false;
        inner.task_running = true;
        drop(inner);
        // Push saved receiver settings into the device.
        let (bins, avg, flatten) = {
            let i = self.inner.lock().await;
            (i.spectrum_bins, i.spectrum_avg, i.spectrum_flatten)
        };
        self.device.set_spectrum_bins(bins);
        self.device.set_waterfall_config(Some(avg), Some(flatten));
        let eng = self.clone();
        let handle = tokio::spawn(AssertSend(Box::pin(async move {
            eng.run().await;
        })));
        *self.task.lock().unwrap_or_else(|e| e.into_inner()) = Some(handle);
    }

    pub async fn stop(&self) {
        {
            let mut inner = self.inner.lock().await;
            inner.scan_paused = false;
            inner.stop = true;
            inner.reload = true;
            inner.tune_save_gen += 1;
            if let Some(payload) = inner.manual.clone() {
                let _ = payload;
            }
            inner.manual = None;
        }
        for _ in 0..250 {
            if !self.inner.lock().await.task_running {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        self.stop_decoder().await;
        if self.inner.lock().await.task_running {
            let handle = self.task.lock().unwrap_or_else(|e| e.into_inner()).take();
            if let Some(handle) = handle {
                handle.abort();
                let _ = handle.await;
            }
            let _ = self.device.close().await;
            let mut inner = self.inner.lock().await;
            inner.opened = false;
            inner.task_running = false;
        }
        self.stop_iq_recording().await;
        {
            let mut inner = self.inner.lock().await;
            inner.state = "idle".into();
        }
        self.clear_activity();
        self.emit_state().await;
    }

    /// Stop a shard worker engine (used by the extra-scan-view fan-out).
    pub async fn stop_worker(&self) {
        {
            let mut inner = self.inner.lock().await;
            inner.scan_paused = false;
            inner.stop = true;
            inner.reload = true;
        }
        let handle = self.task.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(mut handle) = handle {
            if tokio::time::timeout(Duration::from_secs(2), &mut handle).await.is_err() {
                handle.abort();
                let _ = handle.await;
            }
        }
        // Make sure the view unregisters its extra scan slot even after abort.
        self.clear_activity();
        self.stop_decoder().await;
        let _ = self.device.close().await;
    }

    pub async fn stop_scan(&self) -> bool {
        {
            let mut inner = self.inner.lock().await;
            if inner.scan_paused || !inner.task_running {
                return false;
            }
            if inner.state != "scanning" && inner.state != "recording" {
                return false;
            }
            inner.scan_paused = true;
            inner.reload = true;
        }
        for _ in 0..100 {
            if self.inner.lock().await.state == "idle" {
                break;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
        true
    }

    // -- snapshot -----------------------------------------------------------
    pub async fn snapshot(&self) -> Value {
        let p = self.profile();
        let (scan_tile, active_channels) = self.activity_snapshot();
        let mut inner = self.inner.lock().await;
        let info = self.device.info();
        let bw = inner
            .bandwidth_hz
            .map(|v| v as u64)
            .unwrap_or_else(|| default_bandwidth(&inner.current_mode) as u64);
        let mut device_json = serde_json::to_value(&info).unwrap_or_else(|_| json!({}));
        let gain_max_db = self.device.gain_max_db();
        if let Some(obj) = device_json.as_object_mut() {
            obj.insert("gain_max_db".into(), json!(gain_max_db));
        }
        let mut v = json!({
            "sdr": info.id,
            "state": inner.state,
            "freq": inner.current_freq,
            "mode": inner.current_mode,
            "rssi": round1(inner.rssi),
            "snr": round1(inner.snr),
            "noise_floor": round1(inner.noise_floor),
            "profile": p.name,
            "device": device_json,
            "gain_max_db": gain_max_db,
            "manual_record": inner.manual_record,
            "fft": inner.spectrum_bins,
            "bandwidth_hz": bw,
            "bandwidth_by_mode": inner.bandwidth_by_mode,
            "sample_rate": info.sample_rate,
            "spectrum_avg": inner.spectrum_avg,
            "spectrum_flatten": inner.spectrum_flatten,
            "spectrum_fps": inner.spectrum_fps,
            "channel_filter_window": inner.filter_window,
            "channel_filter_order": inner.filter_order,
            "filter_audio": inner.filter_audio,
            "wideband_scan_channels": config::global().wideband_scan_channels.load(Ordering::Relaxed),
            "wideband_scan_dwell_ms": config::global().wideband_scan_dwell_ms.load(Ordering::Relaxed),
            "wideband_peak_scan": config::global().wideband_peak_scan(),
            "wideband_peak_observe_ms": config::global().wideband_peak_observe_ms(),
            "wideband_tile_percent": config::global().wideband_tile_percent(),
            "wideband_nearest_peak": config::global().wideband_nearest_peak(),
            "wideband_tile_hz": wideband::tile_width_hz(self.device.sample_rate().max(240_000) as f64),
            "squelch_db": round1(p.squelch_db),
            "noise_gate": config::global().noise_gate(),
            "lo_freq": inner.lo_freq,
            "offset_hz": inner.offset_hz,
            "scan_tile": scan_tile.as_ref().map(|t| t.to_json()).unwrap_or(Value::Null),
            "active_channels": active_channels
                .iter()
                .map(|c| c.to_json())
                .collect::<Vec<_>>(),
            "decoder": self.decoder_snapshot(&mut inner),
            "uvd": self.uvd_snapshot(),
        });
        let devs = self.devices_snapshot_with(&inner);
        if let (Some(obj), Some(dobj)) = (v.as_object_mut(), devs.as_object()) {
            for (k, val) in dobj {
                obj.insert(k.clone(), val.clone());
            }
        }
        v
    }

    fn decoder_snapshot(&self, inner: &mut Inner) -> Value {
        if let Some(decoder) = inner.decoder.as_ref() {
            return decoder.info();
        }
        if !inner.decoder_checked {
            inner.decoder_available = find_dsd_fme().is_some();
            inner.decoder_checked = true;
        }
        json!({
            "available": inner.decoder_available,
            "running": false,
            "mode": "",
            "trunking": false,
            "sync": false,
            "tg": null,
            "src": null,
            "nac": null,
            "ran": null,
            "cc": null,
            "slot": null
        })
    }

    // -- digital decoder (DSD-FME) -----------------------------------------
    async fn ensure_decoder(self: &Arc<Self>, mode: &str, trunking: bool) -> bool {
        if !is_digital(mode) {
            return false;
        }
        let dsd_trunking = if config::is_initialized() {
            config::global().dsd_trunking
        } else {
            true
        };
        let want_trunk = trunking && dsd_trunking;
        let key = (mode.to_string(), want_trunk);
        {
            let inner = self.inner.lock().await;
            if let Some(decoder) = inner.decoder.as_ref() {
                if inner.decoder_key.as_ref() == Some(&key) && decoder.alive() {
                    return true;
                }
            }
        }
        self.stop_decoder().await;
        {
            let mut inner = self.inner.lock().await;
            inner.decoder_checked = true;
            if find_dsd_fme().is_none() {
                inner.decoder_available = false;
                if !inner.decoder_warned.iter().any(|m| m == mode) {
                    inner.decoder_warned.push(mode.to_string());
                    drop(inner);
                    self.hub.publish_json(&json!({
                        "type": "warn",
                        "message": format!("DSD-FME decoder not found: mode {} unavailable", mode.to_uppercase())
                    }));
                }
                return false;
            }
            inner.decoder_available = true;
        }
        let engine_weak = Arc::downgrade(self);
        let tune_weak = engine_weak.clone();
        let on_tune: TuneCallback = Arc::new(move |freq: i64| -> BoxFutureBool {
            let weak = tune_weak.clone();
            Box::pin(async move {
                match weak.upgrade() {
                    Some(engine) => engine.decoder_tune(freq).await,
                    None => false,
                }
            })
        });
        let freq_weak = engine_weak.clone();
        let get_freq: GetFreqCallback = Arc::new(move || match freq_weak.upgrade() {
            Some(engine) => engine.freq_cache.load(Ordering::Relaxed) as i64,
            None => 0,
        });
        let decoder = match DsdFmeDecoder::new(mode, want_trunk, on_tune, get_freq) {
            Ok(d) => Arc::new(d),
            Err(exc) => {
                eprintln!("[scan] cannot start DSD-FME decoder ({mode}): {exc}");
                let warn = {
                    let mut inner = self.inner.lock().await;
                    if !inner.decoder_warned.iter().any(|m| m == mode) {
                        inner.decoder_warned.push(mode.to_string());
                        true
                    } else {
                        false
                    }
                };
                if warn {
                    self.hub.publish_json(&json!({
                        "type": "warn",
                        "message": format!("DSD-FME decoder failed: {exc}")
                    }));
                }
                return false;
            }
        };
        if let Err(exc) = decoder.start().await {
            eprintln!("[scan] cannot start DSD-FME decoder ({mode}): {exc}");
            let _ = decoder.stop().await;
            let warn = {
                let mut inner = self.inner.lock().await;
                if !inner.decoder_warned.iter().any(|m| m == mode) {
                    inner.decoder_warned.push(mode.to_string());
                    true
                } else {
                    false
                }
            };
            if warn {
                self.hub.publish_json(&json!({
                    "type": "warn",
                    "message": format!("DSD-FME decoder failed: {exc}")
                }));
            }
            return false;
        }
        let mut inner = self.inner.lock().await;
        inner.decoder = Some(decoder);
        inner.decoder_key = Some(key);
        true
    }

    async fn stop_decoder(&self) {
        let decoder = {
            let mut inner = self.inner.lock().await;
            inner.decoder_key = None;
            inner.decoder.take()
        };
        if let Some(decoder) = decoder {
            decoder.stop().await;
        }
    }

    /// RIGCTL request from DSD-FME trunking: move VFO to a voice channel.
    async fn decoder_tune(self: &Arc<Self>, freq: i64) -> bool {
        if freq < 100_000 || freq > 9_000_000_000 {
            return false;
        }
        let (mode, lo) = {
            let inner = self.inner.lock().await;
            let Some((_, mode)) = inner.manual.clone() else { return false };
            if !inner.listen_active {
                return false;
            }
            if !is_digital(&mode) {
                return false;
            }
            let lo = if inner.lo_freq > 0 { inner.lo_freq } else { inner.current_freq };
            (mode, lo)
        };
        let info = self.device.info();
        let min_freq = info.min_freq as i64;
        let max_freq = if info.max_freq == 0 { 9_000_000_000 } else { info.max_freq as i64 };
        if freq < min_freq || freq > max_freq {
            return false;
        }
        let sr = self.device.sample_rate();
        let sr = if sr == 0 { 240_000 } else { sr } as f64;
        let limit = sr * 0.47;
        if lo > 0 && ((freq - lo as i64).abs() as f64) <= limit {
            let delta = freq - lo as i64;
            if !self.device.set_offset(delta) {
                return false;
            }
            let mut inner = self.inner.lock().await;
            inner.offset_hz = delta;
            inner.current_freq = freq as u64;
            self.freq_cache.store(freq as u64, Ordering::Relaxed);
        } else {
            match self.device.tune(freq as u64, &mode).await {
                Ok(()) => {}
                Err(exc) => {
                    eprintln!("[scan] trunking retune to {freq} failed: {exc}");
                    return false;
                }
            }
            let _ = self.device.set_offset(0);
            let mut inner = self.inner.lock().await;
            inner.lo_freq = freq as u64;
            inner.offset_hz = 0;
            inner.current_freq = freq as u64;
            self.freq_cache.store(freq as u64, Ordering::Relaxed);
        }
        eprintln!("[scan] trunking: VFO -> {:.4} MHz", freq as f64 / 1e6);
        self.emit_state().await;
        true
    }

    fn uvd_snapshot(&self) -> Value {
        if let Some(snapshot) = self.device.uvd_snapshot() {
            return snapshot;
        }
        json!({
            "selected": false, "running": false, "status": "Сканер не вибраний",
            "scanner_id": null, "scanner_name": null, "freq_hz": 740_000_000u64,
            "sample_rate": 0, "messages": [], "messages_total": 0, "last_message_ts": null
        })
    }

    fn devices_snapshot_with(&self, inner: &Inner) -> Value {
        if let Some(devices) = self.device.describe_devices() {
            let multi = devices.len() > 1;
            return self.decorate(json!({"devices": devices, "multi": multi}), &inner.state);
        }
        let info = self.device.info();
        let connected = info.connected;
        let span = if self.device.sample_rate() > 0 {
            self.device.sample_rate() as f64
        } else {
            info.sample_rate as f64
        };
        let mut item = serde_json::to_value(&info).unwrap_or_else(|_| json!({}));
        if let Some(gp) = self.device.gain_profile() {
            if let (Some(obj), Some(extra)) = (item.as_object_mut(), gp.to_json().as_object()) {
                for (k, v) in extra {
                    obj.insert(k.clone(), v.clone());
                }
            }
        }
        if let Some(hw) = self.device.hardware_options() {
            if let (Some(obj), Some(extra)) = (item.as_object_mut(), hw.as_object()) {
                for (k, v) in extra {
                    obj.insert(k.clone(), v.clone());
                }
            }
        }
        if let Some(obj) = item.as_object_mut() {
            obj.insert("role".into(), json!(if connected { "active" } else { "waiting" }));
            obj.insert("connected".into(), json!(connected));
            obj.insert("error".into(), json!(self.device.last_error()));
            obj.insert("center_hz".into(), json!(if connected { inner.lo_freq.max(inner.current_freq) } else { 0 }));
            obj.insert("slice_offset_hz".into(), json!(0.0));
            obj.insert("span_hz".into(), json!(round1(span)));
            obj.insert("usable_hz".into(), json!(round1(span)));
            obj.insert("gain_max_db".into(), json!(round1(self.device.gain_max_db())));
            obj.insert("psd_age_ms".into(), Value::Null);
        }
        self.decorate(json!({"devices": [item], "multi": false}), &inner.state)
    }

    fn decorate(&self, mut result: Value, state: &str) -> Value {
        let connected_devices = {
            let mut connected = 0usize;
            if let Some(devices) = result.get_mut("devices").and_then(|d| d.as_array_mut()) {
                for item in devices.iter_mut() {
                    let Some(obj) = item.as_object_mut() else { continue };
                    let is_connected = obj
                        .get("connected")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(false);
                    if is_connected {
                        connected += 1;
                    }
                    let sample_rate = obj
                        .get("sample_rate")
                        .and_then(|v| v.as_u64())
                        .unwrap_or(0);
                    obj.entry("work_role".to_string()).or_insert_with(|| json!("both"));
                    obj.entry("active".to_string()).or_insert_with(|| json!(is_connected));
                    obj.entry("scan_active".to_string()).or_insert_with(|| json!(false));
                    obj.entry("in_panorama".to_string()).or_insert_with(|| json!(is_connected));
                    obj.entry("desired_rate".to_string()).or_insert_with(|| json!(sample_rate));
                    obj.entry("rate_choices".to_string()).or_insert_with(|| json!([]));
                    obj.entry("gain_max_db".to_string()).or_insert_with(|| json!(50.0));
                    let work_role = obj
                        .get("work_role")
                        .and_then(|v| v.as_str())
                        .unwrap_or("both")
                        .to_string();
                    let active = obj.get("active").and_then(|v| v.as_bool()).unwrap_or(false);
                    let scan_active = obj
                        .get("scan_active")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(false);
                    let in_panorama = obj
                        .get("in_panorama")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(false);
                    let activity = if !is_connected {
                        "waiting"
                    } else if work_role == "uvd" {
                        "uvd"
                    } else if (state == "scanning" || state == "recording") && scan_active {
                        state
                    } else if state == "listening" && active {
                        "listening"
                    } else if in_panorama {
                        "spectrum"
                    } else if work_role == "scan" || work_role == "both" {
                        "scan_ready"
                    } else {
                        "standby"
                    };
                    obj.insert("activity".into(), json!(activity));
                }
            }
            connected
        };
        let overlap = (config::global().multi_overlap_fraction() * 10000.0).round_ties_even() / 100.0;
        let span_choices = self.device.span_choices();
        let panorama_slices = self.device.panorama_slices();
        if let Some(obj) = result.as_object_mut() {
            obj.insert("connected_devices".into(), json!(connected_devices));
            obj.insert("multi_overlap_percent".into(), json!(overlap));
            obj.insert("span_choices".into(), Value::Array(span_choices));
            obj.insert("panorama_slices".into(), Value::Array(panorama_slices));
        }
        result
    }

    pub async fn devices_json(&self) -> Vec<Value> {
        let inner = self.inner.lock().await;
        self.devices_snapshot_with(&inner)
            .get("devices")
            .and_then(|d| d.as_array())
            .cloned()
            .unwrap_or_default()
    }

    // -- setters ------------------------------------------------------------
    pub async fn set_profile(&self, profile: ScanProfile) {
        *self.profile.write().unwrap() = profile;
        self.inner.lock().await.reload = true;
        self.clear_activity();
        self.emit_state().await;
    }

    pub async fn restore_last_tune(&self) -> bool {
        let cfg = config::global();
        let Some(data) = cfg.load_last_tune() else { return false };
        if data.lo < 100_000 || data.lo > 9_000_000_000 {
            return false;
        }
        let offset = if (-32_000_000.0..=32_000_000.0).contains(&data.offset) { data.offset } else { 0.0 };
        let mode = if valid_mode(&data.mode) { data.mode } else { "nfm".into() };
        let mut inner = self.inner.lock().await;
        inner.lo_freq = data.lo;
        inner.offset_hz = offset.round() as i64;
        inner.current_freq = (data.lo as f64 + offset).round() as u64;
        self.freq_cache.store(inner.current_freq, Ordering::Relaxed);
        inner.current_mode = mode.clone();
        inner.manual = Some((data.lo, mode));
        inner.reload = false;
        drop(inner);
        self.clear_activity();
        true
    }

    async fn schedule_tune_save(self: &Arc<Self>, lo: u64, offset: i64, mode: String) {
        let gen = {
            let mut inner = self.inner.lock().await;
            inner.tune_save_gen += 1;
            inner.tune_save_gen
        };
        let engine_weak = self.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(350)).await;
            let current = engine_weak.inner.lock().await.tune_save_gen;
            if current == gen {
                config::global().save_last_tune(lo, offset as f64, &mode);
            }
        });
    }

    fn apply_mode_bandwidth(&self, inner: &mut Inner, mode: &str) {
        let saved = inner.bandwidth_by_mode.get(mode).copied();
        inner.bandwidth_hz = saved;
        self.device.set_bandwidth(saved);
    }

    pub async fn set_spectrum_bins(&self, bins_arg: Value) -> bool {
        let Some(value) = json_u64(&bins_arg) else { return false };
        if value < 128 || value > 4096 || (value & (value - 1)) != 0 {
            return false;
        }
        let mut inner = self.inner.lock().await;
        inner.spectrum_bins = value as usize;
        self.device.set_spectrum_bins(value as usize);
        let mut patch = serde_json::Map::new();
        patch.insert("spectrum_fft".into(), json!(value));
        config::global().save_receiver_settings(&patch);
        true
    }

    pub async fn set_waterfall_config(&self, avg: Option<Value>, flatten: Option<Value>) {
        let mut inner = self.inner.lock().await;
        let mut changed = false;
        let mut patch = serde_json::Map::new();
        if let Some(a) = avg {
            if let Some(v) = json_f64(&a) {
                let value = (v as i64).clamp(1, 12) as u32;
                if value != inner.spectrum_avg {
                    inner.spectrum_avg = value;
                    changed = true;
                    patch.insert("spectrum_avg".into(), json!(value));
                }
            }
        }
        if let Some(f) = flatten {
            let value = json_bool(&f);
            if value != inner.spectrum_flatten {
                inner.spectrum_flatten = value;
                changed = true;
                patch.insert("spectrum_flatten".into(), json!(value));
                patch.insert("spectrum_flatten_ver".into(), json!(2));
            }
        }
        if changed {
            if !patch.is_empty() {
                config::global().save_receiver_settings(&patch);
            }
            self.device.set_waterfall_config(Some(inner.spectrum_avg), Some(inner.spectrum_flatten));
        }
    }

    pub async fn set_spectrum_fps(&self, fps: Option<Value>) -> bool {
        let value = config::normalize_spectrum_fps(fps.as_ref());
        let mut inner = self.inner.lock().await;
        if value == inner.spectrum_fps {
            return true;
        }
        inner.spectrum_fps = value.clone();
        inner.spectrum_fps_min_interval = if value == "auto" {
            0.0
        } else {
            let f = value.parse::<f64>().unwrap_or(0.0);
            if f > 0.0 { (1.0 / f - 0.004).max(0.02).min(0.25) } else { 0.0 }
        };
        self.device.set_spectrum_fps(&value);
        let mut patch = serde_json::Map::new();
        patch.insert("spectrum_fps".into(), json!(value));
        config::global().save_receiver_settings(&patch);
        true
    }

    pub async fn set_channel_filter(&self, window: Option<Value>, order: Option<Value>, audio: Option<Value>) -> bool {
        let mut inner = self.inner.lock().await;
        let mut changed = false;
        if let Some(w) = window.as_ref().filter(|v| !v.is_null()) {
            let s = value_to_string(w);
            let nw = config::normalize_filter_window(&s);
            if nw != inner.filter_window {
                inner.filter_window = nw;
                changed = true;
            }
        }
        if let Some(o) = order.as_ref().filter(|v| !v.is_null()) {
            let no = config::normalize_filter_order(Some(o));
            if no != inner.filter_order {
                inner.filter_order = no;
                changed = true;
            }
        }
        if let Some(a) = audio.as_ref().filter(|v| !v.is_null()) {
            let na = json_bool(a);
            if na != inner.filter_audio {
                inner.filter_audio = na;
                changed = true;
            }
        }
        self.device.set_channel_filter(Some(&inner.filter_window), Some(inner.filter_order), Some(inner.filter_audio));
        if changed {
            let mut patch = serde_json::Map::new();
            patch.insert("channel_filter_window".into(), json!(inner.filter_window));
            patch.insert("channel_filter_order".into(), json!(inner.filter_order));
            patch.insert("filter_audio".into(), json!(inner.filter_audio));
            config::global().save_receiver_settings(&patch);
        }
        true
    }

    pub async fn set_bandwidth(&self, hz: Value, mode: Option<Value>) -> bool {
        let Some(value) = json_u64(&hz) else { return false };
        if !(500..=250_000).contains(&value) {
            return false;
        }
        let mut inner = self.inner.lock().await;
        let mode_key = mode
            .as_ref()
            .filter(|v| !v.is_null())
            .map(value_to_string)
            .map(|s| s.trim().to_lowercase())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| inner.current_mode.clone());
        inner.bandwidth_by_mode.insert(mode_key.clone(), value as u32);
        let mut patch = serde_json::Map::new();
        patch.insert("bandwidth_by_mode".into(), json!(inner.bandwidth_by_mode));
        config::global().save_receiver_settings(&patch);
        if mode_key == inner.current_mode {
            inner.bandwidth_hz = Some(value as u32);
            self.device.set_bandwidth(Some(value as u32));
        }
        true
    }

    pub async fn set_wideband_config(
        &self,
        channels: Option<Value>,
        dwell_ms: Option<Value>,
        tile_percent: Option<Value>,
        nearest_peak: Option<Value>,
    ) -> bool {
        let cfg = config::global();
        let mut changed = false;
        let mut patch = serde_json::Map::new();
        if let Some(t) = tile_percent.filter(|v| !v.is_null()) {
            let Some(v) = json_f64(&t) else { return false };
            if !v.is_finite() || v < 0.0 || v > 100.0 {
                return false;
            }
            let value = config::normalize_tile_percent(v);
            if (value - cfg.wideband_tile_percent()).abs() > 1e-9 {
                cfg.wideband_tile_percent.store(value.to_bits(), Ordering::Relaxed);
                patch.insert("wideband_tile_percent".into(), json!(value));
                changed = true;
            }
        }
        if let Some(n) = nearest_peak.filter(|v| !v.is_null()) {
            let value = match &n {
                Value::Bool(b) => *b,
                Value::Number(num) => num.as_f64().map(|x| x != 0.0).unwrap_or(false),
                Value::String(text) => match text.trim().to_lowercase().as_str() {
                    "1" | "true" | "yes" | "on" => true,
                    "0" | "false" | "no" | "off" => false,
                    _ => return false,
                },
                _ => return false,
            };
            if value != cfg.wideband_nearest_peak() {
                cfg.wideband_nearest_peak.store(value, Ordering::Relaxed);
                patch.insert("wideband_nearest_peak".into(), json!(value));
                changed = true;
            }
        }
        if let Some(c) = channels.filter(|v| !v.is_null()) {
            let Some(v) = json_f64(&c) else { return false };
            let value = (v as i64).clamp(1, 32) as u32;
            if value != cfg.wideband_scan_channels.load(Ordering::Relaxed) {
                cfg.wideband_scan_channels.store(value, Ordering::Relaxed);
                patch.insert("wideband_scan_channels".into(), json!(value));
                changed = true;
            }
        }
        if let Some(d) = dwell_ms.filter(|v| !v.is_null()) {
            let Some(v) = json_f64(&d) else { return false };
            let value = (v as i64).clamp(50, 10_000) as u32;
            if value != cfg.wideband_scan_dwell_ms.load(Ordering::Relaxed) {
                cfg.wideband_scan_dwell_ms.store(value, Ordering::Relaxed);
                patch.insert("wideband_scan_dwell_ms".into(), json!(value));
                changed = true;
            }
        }
        if !patch.is_empty() {
            cfg.save_receiver_settings(&patch);
            self.inner.lock().await.reload = true;
            self.clear_activity();
        }
        changed
    }

    pub async fn set_ignored_freq(&self, freq: Value, ignored: bool) -> bool {
        let Some(value) = json_u64(&freq) else { return false };
        if value == 0 {
            return false;
        }
        let mut profile = self.profile.write().unwrap();
        let mut current = profile.ignored_freqs.clone();
        current.sort();
        current.dedup();
        if ignored {
            if !current.contains(&value) {
                current.push(value);
                current.sort();
            }
        } else {
            current.retain(|v| *v != value);
        }
        profile.ignored_freqs = current;
        true
    }

    pub fn is_ignored(&self, freq: u64) -> bool {
        self.profile.read().unwrap().ignored_freqs.contains(&freq)
    }

    pub async fn set_offset(self: &Arc<Self>, hz: Value) -> bool {
        let Some(value) = json_f64(&hz) else { return false };
        let mut inner = self.inner.lock().await;
        if !inner.scan_paused && (inner.state == "scanning" || inner.state == "recording") {
            return false;
        }
        let sr = self.device.sample_rate().max(240_000) as f64;
        let limit = (sr * 0.47).floor() as i64;
        let value = (value.round() as i64).clamp(-limit, limit);
        if !self.device.set_offset(value) {
            return false;
        }
        inner.offset_hz = value;
        if inner.manual.is_none() {
            let lo = if inner.lo_freq > 0 { inner.lo_freq } else if inner.current_freq > 0 { inner.current_freq } else { 145_500_000 };
            inner.lo_freq = lo;
            inner.manual = Some((lo, inner.current_mode.clone()));
            inner.current_freq = (lo as f64 + value as f64).round() as u64;
            self.freq_cache.store(inner.current_freq, Ordering::Relaxed);
        } else {
            let lo = inner.manual.as_ref().unwrap().0;
            inner.lo_freq = lo;
            inner.current_freq = (lo as f64 + value as f64).round() as u64;
            self.freq_cache.store(inner.current_freq, Ordering::Relaxed);
            drop(inner);
            self.emit_state().await;
            inner = self.inner.lock().await;
        }
        let (lo, mode) = (inner.manual.as_ref().map(|m| m.0).unwrap_or(0), inner.current_mode.clone());
        let off = inner.offset_hz;
        drop(inner);
        self.clear_activity();
        self.schedule_tune_save(lo, off, mode).await;
        true
    }

    pub async fn set_gain(self: &Arc<Self>, db: Value) -> bool {
        // Clamp to the receiver's real ceiling (B200mini 76 dB, others 50 dB;
        // multi-SDR reports the smallest connected maximum).
        let raw_limit = self.device.gain_max_db();
        let limit = if raw_limit.is_finite() && raw_limit > 0.0 { raw_limit } else { 50.0 };
        let value: Option<f64> = if db.is_null() {
            None
        } else if let Some(s) = db.as_str() {
            let t = s.trim().to_lowercase();
            if t.is_empty() || t == "auto" {
                None
            } else {
                match t.replace(',', ".").parse::<f64>() {
                    Ok(v) if v.is_finite() => Some(v.clamp(0.0, limit)),
                    _ => return false,
                }
            }
        } else if let Some(v) = db.as_f64() {
            if !v.is_finite() {
                return false;
            }
            Some(v.clamp(0.0, limit))
        } else {
            return false;
        };
        if !self.device.set_gain(value).await {
            return false;
        }
        let gen = {
            let mut inner = self.inner.lock().await;
            inner.gain_save_gen += 1;
            inner.gain_save_gen
        };
        let engine = self.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(600)).await;
            let cur = engine.inner.lock().await.gain_save_gen;
            if cur == gen {
                config::global().save_gain(value);
            }
        });
        true
    }

    pub async fn set_sample_rate(&self, hz: Value) -> bool {
        let Some(value) = json_u64(&hz) else { return false };
        let info = self.device.info();
        let mut max_rate = info.max_sample_rate.max(3_200_000);
        max_rate = max_rate.max(self.device.sample_rate_limit() as u64);
        max_rate = max_rate.max(3_200_000);
        if value < 240_000 || value > max_rate {
            return false;
        }
        if !self.device.set_sample_rate(value as u32).await {
            return false;
        }
        let saved_rate = if self.device.is_multi() {
            let base = self.device.base_sample_rate();
            if base > 0 { base } else { value as u32 }
        } else {
            value as u32
        };
        {
            let mut inner = self.inner.lock().await;
            inner.saved_sample_rate = saved_rate;
            inner.sample_rate_applied = true;
        }
        let mut patch = serde_json::Map::new();
        patch.insert("sample_rate".into(), json!(saved_rate));
        config::global().save_receiver_settings(&patch);
        true
    }

    pub async fn set_mode(self: &Arc<Self>, mode: Value) -> bool {
        let value = value_to_string(&mode).trim().to_lowercase();
        if !valid_mode(&value) {
            return false;
        }
        let mut inner = self.inner.lock().await;
        if let Some((lo, old_mode)) = inner.manual.clone() {
            if value != old_mode {
                inner.manual = Some((lo, value.clone()));
                inner.current_mode = value.clone();
                inner.current_freq = (lo as f64 + inner.offset_hz as f64).round() as u64;
                self.freq_cache.store(inner.current_freq, Ordering::Relaxed);
                self.apply_mode_bandwidth(&mut inner, &value);
                let off = inner.offset_hz;
                drop(inner);
                self.schedule_tune_save(lo, off, value).await;
                self.emit_state().await;
            }
            return true;
        }
        inner.current_mode = value.clone();
        self.apply_mode_bandwidth(&mut inner, &value);
        drop(inner);
        self.emit_state().await;
        true
    }

    pub async fn set_device_config(&self, dev_id: Option<Value>, role: Option<Value>, sample_rate: Option<Value>) -> bool {
        let id_s = dev_id.as_ref().filter(|v| !v.is_null()).map(value_to_string);
        let role_s = role.as_ref().filter(|v| !v.is_null()).map(value_to_string);
        let rate_v = sample_rate.as_ref().filter(|v| !v.is_null()).and_then(json_u64);
        if let Some(result) = self.device.apply_device_config(id_s.as_deref(), role_s.as_deref(), rate_v.map(|v| v as u32)).await {
            if result {
                self.emit_state().await;
            }
            return result;
        }
        let info = self.device.info();
        if let Some(rate) = rate_v {
            if id_s.as_deref().map(|s| s == info.id).unwrap_or(true) {
                let ok = self.set_sample_rate(json!(rate)).await;
                if ok {
                    self.emit_state().await;
                }
                return ok;
            }
        }
        false
    }

    pub async fn set_multi_overlap(&self, percent: Value) -> bool {
        let Some(value) = json_f64(&percent) else { return false };
        if !value.is_finite() || !(0.0..=50.0).contains(&value) {
            return false;
        }
        self.device.set_multi_overlap(value).await
    }

    pub async fn set_multi_overlap_raw(&self, raw: &Value) -> bool {
        let Some(obj) = raw.as_object() else { return false };
        let v = obj.get("percent").or_else(|| obj.get("overlap_percent")).cloned().unwrap_or(Value::Null);
        self.set_multi_overlap(v).await
    }

    // -- tuning -------------------------------------------------------------
    pub async fn tune(self: &Arc<Self>, freq: u64, mode: String) {
        if !self.inner.lock().await.task_running {
            self.start(false).await;
        }
        let mut inner = self.inner.lock().await;
        if !inner.scan_paused && (inner.state == "scanning" || inner.state == "recording") {
            return;
        }
        inner.scan_paused = false;
        let was_same = inner.manual.as_ref().map(|m| m.0 == freq && m.1 == mode).unwrap_or(false);
        inner.offset_hz = 0;
        inner.manual = Some((freq, mode.clone()));
        inner.lo_freq = freq;
        inner.current_freq = freq;
        self.freq_cache.store(freq, Ordering::Relaxed);
        inner.current_mode = mode.clone();
        let same_state = was_same && inner.state == "listening";
        drop(inner);
        // Manual tune leaves any scan tile: no tile is being scanned now.
        self.clear_activity();
        self.schedule_tune_save(freq, 0, mode).await;
        if same_state {
            self.device.set_offset(0);
            self.emit_state().await;
        }
    }

    pub async fn set_manual_record(&self, on: bool) {
        if on {
            {
                let mut inner = self.inner.lock().await;
                if inner.manual.is_none() {
                    drop(inner);
                    self.hub.publish_json(&json!({"type": "warn", "message": "manual record: tune a frequency first"}));
                    return;
                }
                if inner.manual_record {
                    return;
                }
                inner.manual_record = true;
            }
            self.open_manual_record().await;
        } else {
            {
                let inner = self.inner.lock().await;
                if !inner.manual_record {
                    return;
                }
            }
            self.inner.lock().await.manual_record = false;
            self.close_manual_record().await;
        }
        self.emit_state().await;
    }

    async fn open_manual_record(&self) {
        let mut inner = self.inner.lock().await;
        let mode = inner.manual.as_ref().map(|m| m.1.clone()).unwrap_or_else(|| inner.current_mode.clone());
        let freq = if inner.current_freq > 0 { inner.current_freq } else { inner.manual.as_ref().map(|m| m.0).unwrap_or(0) };
        let rec_id = new_id();
        let started = Utc::now();
        let path = path_for(&started, &rec_id, freq, None);
        match WavWriter::create(&path, AUDIO_SR, 1) {
            Ok(wav) => inner.manual_wav = Some(wav),
            Err(e) => {
                inner.manual_record = false;
                eprintln!("[scan] cannot open manual recording: {e}");
                return;
            }
        }
        inner.manual_bytes = 0;
        inner.manual_path = Some(path.clone());
        let info = RecordingInfo {
            id: rec_id,
            sdr: self.device.info().id,
            freq,
            mode,
            name: None,
            started_at: started,
            ended_at: None,
            duration_ms: 0,
            peak_snr: Some(round1(inner.snr)),
            rssi: Some(round1(inner.rssi)),
            codec: config::AUDIO_CODEC.into(),
            sample_rate: AUDIO_SR,
            channels: 1,
            size_bytes: 0,
            path: path.to_string_lossy().to_string(),
            wideband: false,
        };
        inner.manual_info = Some(info.clone());
        drop(inner);
        self.hub.publish_json(&json!({"type": "signal_start", "recording": info.public_value()}));
    }

    async fn close_manual_record(&self) {
        let (wav, info, path) = {
            let mut inner = self.inner.lock().await;
            (inner.manual_wav.take(), inner.manual_info.take(), inner.manual_path.take())
        };
        let (Some(mut wav), Some(mut info), Some(path)) = (wav, info, path) else { return };
        let size = wav.close();
        info.ended_at = Some(Utc::now());
        info.duration_ms = (size / 2 * 1000 / AUDIO_SR as u64) as i64;
        info.size_bytes = size + 44;
        if info.duration_ms < 200 {
            let _ = std::fs::remove_file(&path);
            self.hub.publish_json(&json!({"type": "signal_discard", "rec_id": info.id}));
            return;
        }
        self.storage.add(&info);
        self.hub.publish_json(&json!({"type": "signal_end", "recording": info.public_value()}));
    }

    // -- live IQ recording --------------------------------------------------
    async fn record_iq_chunk(&self, chunk: &AudioChunk) {
        let mut inner = self.inner.lock().await;
        if inner.iq_recorders.is_empty() {
            return;
        }
        if let Some(raw) = chunk.iq_cu8.as_deref() {
            if !raw.is_empty() {
                if let Some(rec) = inner.iq_recorders.first() {
                    rec.push(raw);
                }
            }
        }
        let elapsed = match (inner.iq_record_seconds, inner.iq_record_started) {
            (Some(secs), Some(started)) => started.elapsed().as_secs_f64() >= secs,
            _ => false,
        };
        if elapsed {
            let _ = Self::stop_iq_recordings_locked(&self.device, &self.iq_pump, &mut inner);
        }
    }

    fn iq_recording_status_inner(inner: &Inner) -> Value {
        if inner.iq_recorders.is_empty() {
            return json!({"active": false, "recording": null, "recordings": []});
        }
        let recs: Vec<Value> = inner.iq_recorders.iter().map(|r| r.status()).collect();
        let first = recs[0].clone();
        let mut status = json!({"active": true, "recording": first, "recordings": recs});
        if let Some(secs) = inner.iq_record_seconds {
            if secs != 0.0 {
                let elapsed = inner
                    .iq_record_started
                    .map(|t| t.elapsed().as_secs_f64())
                    .unwrap_or(0.0);
                status["remaining_s"] = json!((secs - elapsed).max(0.0));
            }
        }
        if let Some(err) = inner.iq_recorders.iter().find_map(|r| r.error()) {
            status["error"] = json!(err);
        }
        status
    }

    fn stop_iq_recordings_locked(
        device: &Arc<dyn SdrDevice>,
        pump: &StdMutex<Option<tokio::task::JoinHandle<()>>>,
        inner: &mut Inner,
    ) -> Vec<Value> {
        if let Some(handle) = pump.lock().unwrap_or_else(|e| e.into_inner()).take() {
            handle.abort();
        }
        inner.iq_record_seconds = None;
        inner.iq_record_started = None;
        inner.iq_uses_tap = false;
        // Flush chunks that were already captured before Stop/deadline.
        while let Some((dev_id, raw)) = device.try_iq_tap_chunk() {
            if let Some(rec) = inner
                .iq_recorders
                .iter()
                .find(|r| r.device_id == dev_id)
            {
                rec.push(&raw);
            } else if inner.iq_recorders.len() == 1 {
                inner.iq_recorders[0].push(&raw);
            }
        }
        device.set_iq_recording_selected(false, None);
        let recs: Vec<IqSink> = inner.iq_recorders.drain(..).collect();
        let mut metas = Vec::new();
        for rec in recs {
            if let Some(m) = rec.finish() {
                let name = m.get("name").and_then(|v| v.as_str()).unwrap_or("");
                let dur = m.get("duration_s").and_then(|v| v.as_f64()).unwrap_or(0.0);
                let size = m.get("size_bytes").and_then(|v| v.as_f64()).unwrap_or(0.0);
                eprintln!(
                    "[iq] IQ recording saved: {} ({:.2} s, {:.1} MB)",
                    name,
                    dur,
                    size / 1e6
                );
                metas.push(m);
            }
        }
        metas
    }

    pub async fn iq_recording_status(&self) -> Value {
        let inner = self.inner.lock().await;
        Self::iq_recording_status_inner(&inner)
    }

    pub async fn stop_iq_recordings(&self) -> Vec<Value> {
        let mut inner = self.inner.lock().await;
        Self::stop_iq_recordings_locked(&self.device, &self.iq_pump, &mut inner)
    }

    pub async fn stop_iq_recording(&self) -> Option<Value> {
        self.stop_iq_recordings().await.into_iter().next()
    }

    pub fn iq_record_devices(&self) -> Vec<Value> {
        self.device.iq_record_devices()
    }

    pub async fn start_iq_recording(self: &Arc<Self>, seconds: Option<f64>) -> Result<Value, IqError> {
        self.start_iq_recordings_for(seconds, None).await
    }

    pub async fn start_iq_recording_for(
        self: &Arc<Self>,
        seconds: Option<f64>,
        device_id: Option<&str>,
    ) -> Result<Value, IqError> {
        let ids = device_id.map(|s| vec![s.to_string()]);
        self.start_iq_recordings_for(seconds, ids).await
    }

    pub async fn start_iq_recordings_for(
        self: &Arc<Self>,
        seconds: Option<f64>,
        device_ids: Option<Vec<String>>,
    ) -> Result<Value, IqError> {
        if !self.inner.lock().await.iq_recorders.is_empty() {
            return Ok(self.iq_recording_status().await);
        }
        let devices = self.device.iq_record_devices();
        let requested: Vec<String> = device_ids
            .unwrap_or_default()
            .into_iter()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        let select_all = requested
            .iter()
            .any(|id| id.eq_ignore_ascii_case("all") || id == "*");
        let selected: Vec<Value> = if select_all {
            devices.clone()
        } else if !requested.is_empty() {
            let mut out = Vec::new();
            let mut seen = std::collections::HashSet::new();
            for id in &requested {
                if !seen.insert(id.clone()) {
                    continue;
                }
                let found = devices
                    .iter()
                    .find(|d| d.get("id").and_then(|v| v.as_str()) == Some(id.as_str()))
                    .cloned();
                let Some(found) = found else {
                    return Err(iq::IqError::invalid(
                        "Вибраний приймач не знайдено або він не підтримує запис IQ",
                    ));
                };
                out.push(found);
            }
            out
        } else if devices.len() == 1 {
            vec![devices[0].clone()]
        } else if devices.len() > 1 {
            return Err(iq::IqError::invalid(
                "Підключено кілька приймачів — виберіть приймач для запису IQ",
            ));
        } else {
            Vec::new()
        };
        if selected.is_empty() {
            return Err(iq::IqError::invalid(
                "Немає підключеного приймача, який підтримує запис IQ (не mock)",
            ));
        }
        let info = self.device.info();
        let uses_tap = self.device.iq_tap_available();
        let is_multi = self.device.is_multi();
        let dev_rate = self.device.sample_rate() as f64;
        let cfg = config::global();
        let (lo_freq, current_freq, mode, bandwidth, inner_offset, fft, avg, flatten) = {
            let inner = self.inner.lock().await;
            let mode = if inner.current_mode.is_empty() {
                "nfm".to_string()
            } else {
                inner.current_mode.clone()
            };
            let bandwidth = inner
                .bandwidth_hz
                .map(|v| v as f64)
                .unwrap_or_else(|| default_bandwidth(&mode) as f64);
            let fft = if inner.spectrum_bins == 0 {
                1024
            } else {
                inner.spectrum_bins
            } as i64;
            (
                inner.lo_freq,
                inner.current_freq,
                mode,
                bandwidth,
                inner.offset_hz,
                fft,
                inner.spectrum_avg as i64,
                inner.spectrum_flatten,
            )
        };
        let iq_dir = cfg.iq_recordings_dir();
        let mut recs: Vec<IqRecorder> = Vec::new();
        for sel in &selected {
            let sel_id = sel
                .get("id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let sel_name = sel
                .get("name")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| sel_id.clone());
            let sel_rate = sel
                .get("sample_rate")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            let sel_center = sel
                .get("center_hz")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            let sample_rate = if sel_rate > 0.0 {
                sel_rate
            } else if dev_rate > 0.0 {
                dev_rate
            } else {
                info.sample_rate as f64
            };
            if sample_rate <= 0.0 {
                for r in &recs {
                    let _ = std::fs::remove_file(&r.path);
                }
                return Err(iq::IqError::invalid(
                    "некоректна частота дискретизації для запису IQ",
                ));
            }
            let center = if sel_center > 0.0 {
                sel_center
            } else if !(uses_tap && is_multi) {
                if lo_freq > 0 {
                    lo_freq as f64
                } else if current_freq > 0 {
                    current_freq as f64
                } else {
                    0.0
                }
            } else {
                0.0
            };
            let offset_hz = if uses_tap && center > 0.0 && current_freq > 0 {
                let off = current_freq as f64 - center;
                if off.abs() < sample_rate * 0.5 {
                    off
                } else {
                    0.0
                }
            } else if inner_offset != 0 {
                inner_offset as f64
            } else {
                0.0
            };
            let opts = IqRecorderOptions {
                mode: &mode,
                offset_hz,
                bandwidth_hz: bandwidth,
                fft,
                avg,
                flatten,
                directory: Some(iq_dir.as_path()),
                device_id: Some(sel_id.as_str()),
                device_name: Some(sel_name.as_str()),
            };
            match IqRecorder::new(&cfg.data_dir, sample_rate, center, opts) {
                Ok(rec) => recs.push(rec),
                Err(e) => {
                    for r in &recs {
                        let _ = std::fs::remove_file(&r.path);
                    }
                    return Err(e);
                }
            }
        }
        let started_log: Vec<(String, String, f64, f64)> = recs
            .iter()
            .map(|r| {
                (
                    r.path
                        .file_name()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_default(),
                    r.device_name.clone(),
                    r.sample_rate,
                    r.center_freq,
                )
            })
            .collect();
        let selected_ids: Vec<String> = recs.iter().map(|r| r.device_id.clone()).collect();
        let mut inner = self.inner.lock().await;
        if !inner.iq_recorders.is_empty() {
            for r in &recs {
                let _ = std::fs::remove_file(&r.path);
            }
            drop(recs);
            drop(inner);
            return Ok(self.iq_recording_status().await);
        }
        inner.iq_recorders = recs
            .into_iter()
            .map(|rec| IqSink::spawn(rec, 128))
            .collect();
        inner.iq_uses_tap = uses_tap;
        if selected_ids.len() > 1 {
            self.device
                .set_iq_recording_selected_many(true, &selected_ids);
        } else {
            self.device
                .set_iq_recording_selected(true, selected_ids.first().map(|s| s.as_str()));
        }
        // Safety ceiling when a client disconnects without pressing Stop.
        let mut record_seconds = 300.0f64;
        if let Some(value) = seconds {
            if value > 0.0 {
                record_seconds = value.min(3600.0);
            }
        }
        inner.iq_record_seconds = Some(record_seconds);
        inner.iq_record_started = Some(Instant::now());
        let status = Self::iq_recording_status_inner(&inner);
        drop(inner);
        if uses_tap {
            let engine = self.clone();
            let dev = self.device.clone();
            let handle = tokio::spawn(async move {
                loop {
                    let Some((dev_id, raw)) = dev.iq_tap_tagged_chunk().await else {
                        break;
                    };
                    {
                        let mut inner = engine.inner.lock().await;
                        if inner.iq_recorders.is_empty() {
                            // stopped from another task
                        } else {
                            if let Some(rec) = inner
                                .iq_recorders
                                .iter()
                                .find(|r| r.device_id == dev_id)
                            {
                                rec.push(&raw);
                            } else if inner.iq_recorders.len() == 1 {
                                inner.iq_recorders[0].push(&raw);
                            }
                            let elapsed = match (inner.iq_record_seconds, inner.iq_record_started) {
                                (Some(secs), Some(started)) => {
                                    started.elapsed().as_secs_f64() >= secs
                                }
                                _ => false,
                            };
                            if elapsed {
                                let _ = Self::stop_iq_recordings_locked(
                                    &dev,
                                    &engine.iq_pump,
                                    &mut inner,
                                );
                            }
                        }
                    }
                    if engine.inner.lock().await.iq_recorders.is_empty() {
                        break;
                    }
                }
            });
            *self.iq_pump.lock().unwrap_or_else(|e| e.into_inner()) = Some(handle);
        }
        for (path_name, sel_name, sample_rate, center) in started_log {
            eprintln!(
                "[iq] IQ recording started: {} ({}, {:.3} MS/s, center {:.4} MHz)",
                path_name,
                sel_name,
                sample_rate / 1e6,
                center / 1e6
            );
        }
        Ok(status)
    }

    // -- plan ---------------------------------------------------------------
    async fn build_entry_tasks(&self) -> Vec<(String, Vec<ScanItem>)> {
        let profile = self.profile();
        let bwmap = self.inner.lock().await.bandwidth_by_mode.clone();
        let mut tasks: Vec<(String, Vec<ScanItem>)> = Vec::new();
        let mut total = 0usize;
        for entry in &profile.entries {
            if !entry.enabled || total >= 20_000 {
                continue;
            }
            // `band_search` single-frequency entries are handled as their own
            // full-span peak-search tiles, not as normal plan items.
            if entry.kind == "freq" && entry.band_search {
                continue;
            }
            let mut items: Vec<ScanItem> = Vec::new();
            if entry.kind == "freq" {
                if let Some(f) = entry.freq {
                    items.push((f, entry.mode.clone(), entry.name.clone()));
                }
            } else if let (Some(start), Some(end)) = (entry.start, entry.end) {
                let bw = bwmap
                    .get(&entry.mode)
                    .copied()
                    .unwrap_or_else(|| default_bandwidth(&entry.mode));
                let safe = (bw / 2).max(1_000) as u64;
                let step = entry.step.min(safe).max(1_000);
                let mut freq = start;
                while freq <= end && items.len() < 20_000 {
                    items.push((freq, entry.mode.clone(), entry.name.clone()));
                    freq = match freq.checked_add(step) {
                        Some(v) => v,
                        None => break,
                    };
                }
            }
            if items.is_empty() {
                continue;
            }
            if total + items.len() > 20_000 {
                items.truncate(20_000 - total);
            }
            if items.is_empty() {
                break;
            }
            total += items.len();
            tasks.push((entry.kind.clone(), items));
        }
        tasks
    }

    async fn build_plan(&self) -> Vec<ScanItem> {
        {
            let inner = self.inner.lock().await;
            if let Some(override_plan) = &inner.plan_override {
                return override_plan.clone();
            }
        }
        let mut plan: Vec<ScanItem> = Vec::new();
        for (_kind, items) in self.build_entry_tasks().await {
            plan.extend(items);
        }
        plan
    }

    /// Enabled single-frequency entries with `band_search: true` (range
    /// entries ignore the flag). Worker engines with an override plan have
    /// none.
    async fn build_band_search_tiles(&self) -> Vec<wideband::BandSearchTile> {
        {
            let inner = self.inner.lock().await;
            if inner.plan_override.is_some() {
                return Vec::new();
            }
        }
        let profile = self.profile();
        let mut tiles = Vec::new();
        for entry in &profile.entries {
            if !entry.enabled || entry.kind != "freq" || !entry.band_search {
                continue;
            }
            let Some(freq) = entry.freq else { continue };
            tiles.push(wideband::BandSearchTile {
                freq,
                mode: if entry.mode.is_empty() { "nfm".to_string() } else { entry.mode.clone() },
                name: entry.name.clone(),
            });
            if tiles.len() >= 64 {
                break;
            }
        }
        tiles
    }

    async fn start_scan_worker(
        self: &Arc<Self>,
        view: Arc<dyn SdrDevice>,
        shard: Vec<ScanItem>,
    ) -> Arc<Engine> {
        let worker = Engine::new(view, self.storage.clone(), self.hub.clone());
        {
            let main_inner = self.inner.lock().await;
            let mut w = worker.inner.lock().await;
            w.worker = true;
            w.plan_override = Some(shard);
            w.bandwidth_hz = main_inner.bandwidth_hz;
            w.bandwidth_by_mode = main_inner.bandwidth_by_mode.clone();
            w.spectrum_bins = main_inner.spectrum_bins;
            w.spectrum_avg = main_inner.spectrum_avg;
            w.spectrum_flatten = main_inner.spectrum_flatten;
            w.spectrum_fps = main_inner.spectrum_fps.clone();
            w.filter_window = main_inner.filter_window.clone();
            w.filter_order = main_inner.filter_order;
            w.filter_audio = main_inner.filter_audio;
            w.spectrum_fps_min_interval = main_inner.spectrum_fps_min_interval;
        }
        *worker.profile.write().unwrap() = self.profile.read().unwrap().clone();
        worker.start(false).await;
        worker
    }


    // -- main loop ----------------------------------------------------------
    async fn run(self: Arc<Self>) {
        loop {
            {
                let inner = self.inner.lock().await;
                if inner.stop {
                    break;
                }
            }
            if let Err(e) = self.ensure_open().await {
                if self.inner.lock().await.stop {
                    break;
                }
                eprintln!("[scan] open error: {e}");
                tokio::time::sleep(Duration::from_secs(3)).await;
                continue;
            }
            let (manual, paused) = {
                let inner = self.inner.lock().await;
                (inner.manual.clone(), inner.scan_paused)
            };
            if let Some((freq, mode)) = manual {
                if let Err(e) = self.listen(freq, mode).await {
                    self.handle_loop_error(e).await;
                }
                continue;
            }
            if paused {
                {
                    let mut inner = self.inner.lock().await;
                    inner.reload = false;
                }
                let need_emit = {
                    let mut inner = self.inner.lock().await;
                    if inner.state != "idle" {
                        inner.state = "idle".into();
                        true
                    } else {
                        false
                    }
                };
                if need_emit {
                    self.clear_activity();
                    self.emit_state().await;
                }
                self.idle_waterfall().await;
                continue;
            }
            let mut plan = self.build_plan().await;
            let mut band_tiles = self.build_band_search_tiles().await;
            if plan.is_empty() && band_tiles.is_empty() {
                {
                    let mut inner = self.inner.lock().await;
                    inner.reload = false;
                    if inner.state != "idle" {
                        inner.state = "idle".into();
                    }
                }
                self.clear_activity();
                self.emit_state().await;
                self.idle_keepalive().await;
                continue;
            }
            {
                let mut inner = self.inner.lock().await;
                inner.reload = false;
                inner.state = "scanning".into();
            }
            self.clear_activity();
            self.emit_state().await;
            self.device.set_scanning(true);

            // Separate live VFO audio from the panorama receiver while another
            // receiver scans.
            let mut listen_task: Option<tokio::task::JoinHandle<()>> = None;
            if self.device.listen_stream_separate() {
                let eng = self.clone();
                listen_task = Some(tokio::spawn(async move {
                    eng.forward_separate_listen().await;
                }));
            }
            // Steady-FPS panorama task while the scanner uses another dongle.
            let mut pano_task: Option<tokio::task::JoinHandle<()>> = None;
            if self.device.spectrum_source_separate() {
                {
                    let mut inner = self.inner.lock().await;
                    inner.pano_loop_active = true;
                }
                let eng = self.clone();
                pano_task = Some(tokio::spawn(async move {
                    eng.forward_separate_panorama().await;
                }));
            }

            // Per-entry scan workers on extra scan-role receivers / multi-SDR
            // wideband shards.
            let mut extra_workers: Vec<Arc<Engine>> = Vec::new();
            let has_override = self.inner.lock().await.plan_override.is_some();
            let wb_channels = config::global()
                .wideband_scan_channels
                .load(Ordering::Relaxed) as usize;
            let mut wideband_multi = false;
            let mut wb_slot_entries: Vec<wideband::WidebandSlotEntry> = Vec::new();
            if wb_channels >= 2 {
                wb_slot_entries = wideband::wideband_slots(&self.device);
                wideband_multi = !has_override && wb_slot_entries.len() >= 2;
            }
            if wideband_multi {
                // Several wideband-capable dongles: form groups with the
                // widest span, then assign whole groups to dongles that can
                // cover them and run them concurrently.
                let spans: Vec<u64> = wb_slot_entries
                    .iter()
                    .map(|entry| wideband::wideband_span_hz(&entry.source, &self))
                    .collect();
                let shards = wideband::plan_slot_shards(&plan, &spans, wb_channels);
                if !shards.is_empty() {
                    plan = shards[0].clone();
                }
                for index in 1..shards.len() {
                    let shard = &shards[index];
                    if shard.is_empty() {
                        continue;
                    }
                    let entry = &wb_slot_entries[index];
                    if let Some(view) = wideband::slot_view(&self.device, entry) {
                        extra_workers.push(
                            self.start_scan_worker(view, shard.clone()).await,
                        );
                    }
                }
            } else if !has_override {
                let entry_tasks = self.build_entry_tasks().await;
                let extra_views = self.device.extra_scan_views();
                if !extra_views.is_empty() && !entry_tasks.is_empty() {
                    let ranges: Vec<Vec<ScanItem>> = entry_tasks
                        .iter()
                        .filter(|(kind, _)| kind == "range")
                        .map(|(_, items)| items.clone())
                        .collect();
                    let freqs: Vec<Vec<ScanItem>> = entry_tasks
                        .iter()
                        .filter(|(kind, _)| kind != "range")
                        .map(|(_, items)| items.clone())
                        .collect();
                    let shards = allocate_scan_shards(ranges, freqs, extra_views.len() + 1);
                    if shards.len() > 1 {
                        plan = shards[0].clone();
                        for (view, shard) in extra_views.iter().zip(shards[1..].iter()) {
                            if !shard.is_empty() {
                                extra_workers.push(
                                    self.start_scan_worker(view.clone(), shard.clone()).await,
                                );
                            }
                        }
                    }
                }
            }

            // No wideband-capable receiver (mock backend, etc.): band-search
            // entries gracefully fall back to normal single-channel scans at
            // their configured frequency.
            let has_wb_source = wideband::wideband_source(&self).is_some();
            if !has_wb_source && !band_tiles.is_empty() {
                for tile in band_tiles.drain(..) {
                    plan.push((tile.freq, tile.mode, tile.name));
                }
            }

            // Wideband multi-channel scanner path (port of scan.py).
            let mut wideband_groups: Option<Vec<wideband::WidebandGroup>> = None;
            if !plan.is_empty() && (extra_workers.is_empty() || wideband_multi) && wb_channels >= 2 {
                if let Some(wb_source) = wideband::wideband_source(&self) {
                    let wb_span = wideband::wideband_span_hz(&wb_source, &self);
                    let groups = wideband::tile_groups(&plan, wb_channels, wb_span);
                    let unique_tiles = groups
                        .iter()
                        .map(|g| g.center_hz)
                        .collect::<std::collections::HashSet<_>>()
                        .len();
                    eprintln!(
                        "[scan] wideband scan: up to {} channel(s), {} batch(es) of profile freqs in {} tuning tile(s), span {:.2} MHz",
                        wb_channels,
                        groups.len(),
                        unique_tiles,
                        wb_span as f64 / 1e6
                    );
                    wideband_groups = Some(groups);
                }
            }
            if !band_tiles.is_empty() {
                eprintln!(
                    "[scan] band search: {} full-span tile(s) of {:.2} MHz",
                    band_tiles.len(),
                    wideband::wideband_source(&self)
                        .map(|src| wideband::wideband_span_hz(&src, &self) as f64 / 1e6)
                        .unwrap_or(0.0)
                );
            }

            // One sweep over all tiles: normal wideband/sequential entries
            // and band-search entries are visited in ascending center order.
            enum SweepWork {
                Band(wideband::BandSearchTile),
                Tile {
                    center: u64,
                    batches: Vec<Vec<ScanItem>>,
                },
                Seq(ScanItem),
            }
            let mut work: Vec<(u64, SweepWork)> = Vec::new();
            let mut normal_tiles = 0usize;
            if let Some(groups) = wideband_groups.as_ref() {
                let unique_tiles = groups
                    .iter()
                    .map(|g| g.center_hz)
                    .collect::<std::collections::HashSet<_>>()
                    .len();
                normal_tiles = unique_tiles;
                let mut index = 0usize;
                while index < groups.len() {
                    let center = groups[index].center_hz;
                    let mut batches: Vec<Vec<ScanItem>> = Vec::new();
                    while index < groups.len() && groups[index].center_hz == center {
                        batches.push(groups[index].items.clone());
                        index += 1;
                    }
                    work.push((center, SweepWork::Tile { center, batches }));
                }
            } else {
                for item in &plan {
                    work.push((item.0, SweepWork::Seq(item.clone())));
                }
            }
            let normal_units = normal_tiles.max(
                if wideband_groups.is_none() && !plan.is_empty() { 1 } else { 0 },
            );
            let total_tiles = normal_units + band_tiles.len();
            let single_tile = total_tiles <= 1;
            let normal_persistent =
                single_tile && band_tiles.is_empty() && normal_tiles <= 1;
            let normal_visit: Option<f64> = if normal_persistent {
                None
            } else if normal_tiles > 0 {
                Some((4.0f64 / normal_tiles as f64).max(1.0).min(1.5))
            } else {
                None
            };
            let band_visit: Option<f64> = if single_tile {
                None
            } else {
                Some((4.0f64 / total_tiles.max(1) as f64).max(1.5).min(2.0))
            };
            for tile in &band_tiles {
                work.push((tile.freq, SweepWork::Band(tile.clone())));
            }
            work.sort_by_key(|(center, _)| *center);

            let scan_result: Result<(), String> = async {
                for (_center, entry) in work {
                    if self.abort_flag().await {
                        break;
                    }
                    match entry {
                        SweepWork::Band(tile) => {
                            wideband::scan_band_search(
                                &self,
                                &tile,
                                single_tile,
                                band_visit,
                            )
                            .await?;
                        }
                        SweepWork::Tile { center, batches } => {
                            if batches.len() == 1 && batches[0].len() <= 1 {
                                if let Some(item) = batches[0].first().cloned() {
                                    self.channel(item.0, item.1, item.2).await?;
                                }
                            } else {
                                wideband::scan_tile(
                                    &self,
                                    batches,
                                    Some(center),
                                    normal_persistent,
                                    normal_visit,
                                )
                                .await?;
                            }
                        }
                        SweepWork::Seq(item) => {
                            self.channel(item.0, item.1, item.2).await?;
                        }
                    }
                }
                Ok(())
            }
            .await;

            if let Some(handle) = pano_task {
                handle.abort();
                let _ = handle.await;
            }
            self.inner.lock().await.pano_loop_active = false;
            if let Some(handle) = listen_task {
                handle.abort();
                let _ = handle.await;
            }
            for worker in extra_workers {
                worker.stop_worker().await;
            }
            self.device.set_scanning(false);
            if let Err(e) = scan_result {
                self.handle_loop_error(e).await;
            }
        }
        // shutdown
        {
            let mut inner = self.inner.lock().await;
            if inner.manual_record {
                inner.manual_record = false;
            }
        }
        self.close_manual_record().await;
        self.stop_decoder().await;
        self.device.set_scanning(false);
        let _ = self.device.close().await;
        {
            let mut inner = self.inner.lock().await;
            inner.opened = false;
            inner.state = "idle".into();
            inner.task_running = false;
        }
        self.clear_activity();
        self.emit_state().await;
    }

    async fn handle_loop_error(self: &Arc<Self>, e: String) {
        eprintln!("[scan] loop error: {e}");
        let worker = {
            let mut inner = self.inner.lock().await;
            inner.state = "error".into();
            inner.worker
        };
        self.clear_activity();
        if !worker {
            self.hub.publish_json(&json!({"type": "error", "message": e}));
        }
        self.stop_decoder().await;
        self.device.set_scanning(false);
        self.device.notify_failure();
        let _ = self.device.close().await;
        {
            let mut inner = self.inner.lock().await;
            inner.opened = false;
        }
        tokio::time::sleep(Duration::from_secs(3)).await;
    }

    async fn ensure_open(&self) -> Result<(), String> {
        {
            let inner = self.inner.lock().await;
            if inner.opened {
                return Ok(());
            }
        }
        let mut warned = false;
        let mut last_notify: Option<Instant> = None;
        let is_multi = self.device.is_multi();
        loop {
            if self.inner.lock().await.stop {
                return Ok(());
            }
            let open_timeout = if is_multi { 8 } else { 5 };
            let result: Result<(), String> =
                match tokio::time::timeout(Duration::from_secs(open_timeout), self.device.open()).await {
                    Ok(Ok(())) => Ok(()),
                    Ok(Err(e)) => Err(e),
                    Err(_) => Err("open timeout".to_string()),
                };
            match result {
                Ok(()) => {
                    let (bins, avg, flatten, saved_rate) = {
                        let mut inner = self.inner.lock().await;
                        inner.opened = true;
                        inner.reload = false;
                        (inner.spectrum_bins, inner.spectrum_avg, inner.spectrum_flatten, inner.saved_sample_rate)
                    };
                    self.device.set_spectrum_bins(bins);
                    self.device.set_waterfall_config(Some(avg), Some(flatten));
                    // apply saved sample rate once (MultiDevice.open() already
                    // configured each receiver from the saved per-device rate)
                    let apply_rate = {
                        let mut inner = self.inner.lock().await;
                        if !inner.sample_rate_applied && saved_rate >= 240_000 {
                            inner.sample_rate_applied = true;
                            true
                        } else {
                            false
                        }
                    };
                    if apply_rate && !is_multi {
                        let _ = self.device.set_sample_rate(saved_rate).await;
                    }
                    if warned {
                        eprintln!("[scan] SDR connection restored");
                    }
                    return Ok(());
                }
                Err(e) => {
                    let _ = &e;
                    let _ = self.device.close().await;
                    self.device.set_scanning(false);
                    let notify_now = !is_multi
                        || last_notify
                            .map(|t| t.elapsed() >= Duration::from_secs(5))
                            .unwrap_or(true);
                    if notify_now {
                        last_notify = Some(Instant::now());
                        self.device.notify_failure();
                    }
                    if !warned {
                        eprintln!("[scan] SDR connection failed; retrying");
                        {
                            let mut inner = self.inner.lock().await;
                            inner.state = "error".into();
                        }
                        self.emit_state().await;
                        warned = true;
                    }
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
            }
        }
    }

    // -- reading / emitting -------------------------------------------------
    /// Read one block; digital modes are decoded to 16 kHz voice here.
    pub(crate) async fn read_chunk(self: &Arc<Self>) -> Result<AudioChunk, String> {
        let mut chunk = self.device.read().await?;
        let uses_tap = self.inner.lock().await.iq_uses_tap;
        if !uses_tap {
            self.record_iq_chunk(&chunk).await;
        }
        if let Some(digital) = chunk.digital_pcm.take() {
            let current_mode = self.inner.lock().await.current_mode.clone();
            let mode = chunk
                .digital_mode
                .take()
                .filter(|m| !m.is_empty())
                .unwrap_or(current_mode);
            let mut target = digital.len() / 3;
            target -= target % 2;
            let mut pcm = vec![0u8; target];
            if is_digital(&mode) {
                let manual = self.inner.lock().await.manual.is_some();
                if self.ensure_decoder(&mode, manual).await {
                    let decoder = self.inner.lock().await.decoder.clone();
                    if let Some(decoder) = decoder {
                        decoder.feed(&digital);
                        pcm = decoder.read_pcm16(target).await;
                    }
                }
            }
            chunk.pcm = pcm;
        }
        Ok(chunk)
    }

    fn panorama_interval_for(fps: &str) -> f64 {
        let text = fps.trim().to_lowercase();
        if text.is_empty() || text == "auto" {
            return 0.066;
        }
        match text.parse::<f64>() {
            Ok(value) if value > 0.0 && value.is_finite() => (1.0 / value - 0.004).clamp(0.02, 0.25),
            _ => 0.066,
        }
    }

    async fn panorama_interval(&self) -> f64 {
        let fps = self.inner.lock().await.spectrum_fps.clone();
        Self::panorama_interval_for(&fps)
    }

    async fn publish_panorama_frame(&self) -> bool {
        // Nobody is looking at the Spectrum tab right now — skip snapshot,
        // base64 and JSON work entirely.
        if !self.hub.any_wants_spectrum() {
            return false;
        }
        let Some(frame) = self.device.panorama_frame() else {
            return false;
        };
        if frame.data.is_empty() {
            return false;
        }
        {
            let mut inner = self.inner.lock().await;
            inner.last_pano_emit = Some(Instant::now());
        }
        let squelch = round1(self.profile.read().unwrap().squelch_db);
        let mode = if frame.mode.is_empty() {
            self.inner.lock().await.current_mode.clone()
        } else {
            frame.mode.clone()
        };
        let data = base64::engine::general_purpose::STANDARD.encode(&frame.data);
        self.hub.publish_json(&json!({
            "type": "spectrum",
            "freq": frame.freq,
            "tuned": frame.tuned,
            "offset": frame.offset,
            "mode": mode,
            "sr": round1(frame.span_hz),
            "bins": frame.bins,
            "lo": SPECTRUM_LO_DB,
            "hi": SPECTRUM_HI_DB,
            "squelch_db": squelch,
            "data": data,
        }));
        true
    }

    async fn forward_separate_panorama(self: Arc<Self>) {
        let mut next_at = Instant::now();
        loop {
            if self.inner.lock().await.stop {
                break;
            }
            let _ = self.publish_panorama_frame().await;
            let interval = self.panorama_interval().await;
            next_at += Duration::from_secs_f64(interval);
            let now = Instant::now();
            let delay = if next_at > now {
                next_at - now
            } else {
                next_at = now;
                Duration::from_millis(5)
            };
            tokio::time::sleep(delay).await;
        }
    }

    async fn forward_separate_listen(self: Arc<Self>) {
        let mut seq: u64 = 0;
        loop {
            if self.inner.lock().await.stop {
                break;
            }
            match self.device.listen_read().await {
                Ok(Some(chunk)) => {
                    if chunk.pcm.is_empty() {
                        tokio::time::sleep(Duration::from_millis(5)).await;
                        continue;
                    }
                    self.hub.publish_audio(
                        json!({"type": "audio", "rec_id": "live", "seq": seq, "sr": AUDIO_SR, "rssi": round1(chunk.rssi)}),
                        &chunk.pcm,
                    );
                    tokio::task::yield_now().await;
                    seq += 1;
                }
                Ok(None) => {
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
                Err(_) => {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            }
        }
    }

    pub(crate) async fn emit_spectrum(&self, chunk: &AudioChunk) {
        if self.inner.lock().await.worker {
            return;
        }
        if !self.hub.any_wants_spectrum() {
            return;
        }
        if self.device.spectrum_source_separate() {
            let (pano_loop, last_emit, fps) = {
                let inner = self.inner.lock().await;
                (
                    inner.pano_loop_active,
                    inner.last_pano_emit,
                    inner.spectrum_fps.clone(),
                )
            };
            if pano_loop {
                return;
            }
            if let Some(t) = last_emit {
                let interval = Duration::from_secs_f64(Self::panorama_interval_for(&fps));
                if t.elapsed() < interval {
                    return;
                }
            }
            let _ = self.publish_panorama_frame().await;
            return;
        }
        // Some raw-IQ "spectrum"-only paths (e.g. rtl_tcp) leave
        // `spectrum_bins` at 0 while still attaching the panorama bytes;
        // fall back to the byte length so the waterfall keeps flowing.
        let bins = if chunk.spectrum_bins > 0 {
            chunk.spectrum_bins
        } else {
            chunk.spectrum.as_ref().map(|s| s.len()).unwrap_or(0)
        };
        let Some(spec) = chunk.spectrum.as_ref().filter(|s| !s.is_empty() && bins > 0) else {
            return;
        };
        // Throttle to the configured spectrum FPS (auto ≈ 15): at 50 MS/s a
        // chunk can arrive every ~2 ms, and emitting a 1024-bin panorama for
        // each one floods the LAN (~10 Mbit/s instead of <1 Mbit/s).
        {
            let mut inner = self.inner.lock().await;
            let interval = Duration::from_secs_f64(Self::panorama_interval_for(&inner.spectrum_fps));
            if let Some(t) = inner.last_pano_emit {
                if t.elapsed() < interval {
                    return;
                }
            }
            inner.last_pano_emit = Some(Instant::now());
        }
        let (lo_freq, current_freq, offset_hz, mode, squelch) = {
            let inner = self.inner.lock().await;
            (
                if inner.lo_freq > 0 { inner.lo_freq } else { inner.current_freq },
                inner.current_freq,
                inner.offset_hz,
                inner.current_mode.clone(),
                round1(self.profile.read().unwrap().squelch_db),
            )
        };
        let data = base64::engine::general_purpose::STANDARD.encode(spec);
        self.hub.publish_json(&json!({
            "type": "spectrum",
            "freq": lo_freq,
            "tuned": current_freq,
            "offset": offset_hz,
            "mode": mode,
            "sr": round1(chunk.spectrum_span_hz),
            "bins": bins,
            "lo": SPECTRUM_LO_DB,
            "hi": SPECTRUM_HI_DB,
            "squelch_db": squelch,
            "data": data,
        }));
    }

    fn chunk_snr(&self, inner: &Inner, chunk: &AudioChunk) -> (f64, Option<f64>) {
        if let Some(noise) = chunk.noise_db.filter(|n| n.is_finite()) {
            let noise = noise.clamp(-130.0, -20.0);
            ((chunk.rssi - noise).max(0.0), Some(noise))
        } else {
            (chunk.rssi - inner.noise_floor, None)
        }
    }

    fn update_floor(inner: &mut Inner, rssi: f64) {
        if !inner.floor_init {
            inner.noise_floor = rssi;
            inner.floor_init = true;
            return;
        }
        if rssi < inner.noise_floor {
            inner.noise_floor = inner.noise_floor * 0.5 + rssi * 0.5;
        } else if rssi - inner.noise_floor <= 3.0 {
            inner.noise_floor += 0.02;
        }
        inner.noise_floor = inner.noise_floor.clamp(-130.0, -20.0);
    }

    async fn flush_stale_iq(self: &Arc<Self>) {
        if self.device.drain().await.is_err() {
            let _ = self.read_chunk().await;
        }
    }

    // -- channel scan step --------------------------------------------------
    pub(crate) async fn channel(self: &Arc<Self>, freq: u64, mode: String, name: Option<String>) -> Result<(), String> {
        // Legacy single-channel step: publish the frequency being checked as
        // the current scan tile; the guard clears it on every exit path.
        let _activity_guard = ActivityGuard::new(self);
        let tile_mode = if mode.is_empty() { "nfm".to_string() } else { mode.clone() };
        let span_hz = self.device.sample_rate().max(240_000) as f64;
        let bw_hz = self.mode_bandwidth_hz(&tile_mode).await.max(1) as f64;
        self.set_scan_tile(ScanTileInfo {
            center_hz: freq,
            span_hz,
            low_hz: (freq as f64 - bw_hz / 2.0).max(0.0),
            high_hz: freq as f64 + bw_hz / 2.0,
            band_search: false,
            entry_freq: Some(freq),
            name: name.clone(),
            mode: tile_mode,
        });
        let digital = is_digital(&mode);
        {
            let mut inner = self.inner.lock().await;
            inner.current_freq = freq;
            self.freq_cache.store(freq, Ordering::Relaxed);
            inner.lo_freq = freq;
            inner.offset_hz = 0;
            inner.current_mode = mode.clone();
            inner.pre.clear();
            self.apply_mode_bandwidth(&mut inner, &mode);
        }
        if digital {
            self.ensure_decoder(&mode, false).await;
        }
        self.device.tune(freq, &mode).await?;
        let settle = self.profile.read().unwrap().settle_ms;
        tokio::time::sleep(Duration::from_millis(settle)).await;
        self.inner.lock().await.pre.clear();

        let noise_gate = config::global().noise_gate() && !digital;
        let rf = if noise_gate { Some(config::global().record_filter()) } else { None };
        let confirm_pct = rf.as_ref().map(|f| f.confirm_percent).unwrap_or(33);
        let mut measure_s = (self.profile.read().unwrap().measure_ms as f64 / 1000.0).max(0.08);
        let mut gate_wait = 0.0;
        if let Some(f) = &rf {
            measure_s = measure_s.max(0.30);
            if f.weak_enabled {
                gate_wait = (f.weak_wait_ms / 1000.0).max(0.40);
            }
        }
        let started = Instant::now();
        let deadline = started + Duration::from_secs_f64(measure_s);
        let weak_deadline = if gate_wait > 0.0 { started + Duration::from_secs_f64(measure_s.max(gate_wait)) } else { deadline };
        let hard_deadline = weak_deadline + Duration::from_millis(250);
        let mut peak = -120.0f64;
        let mut chunks = 0u32;
        let mut eval_chunks = 0u32;
        let mut signal_chunks = 0u32;
        let mut eval_time_s = 0.0f64;
        let mut signal_time_s = 0.0f64;
        let mut noise_values: Vec<f64> = Vec::new();
        let mut last_signal_at: Option<Instant> = None;

        let recent_ok = |eval_s: f64, sig_s: f64| -> bool {
            eval_s >= SEQUENTIAL_EVIDENCE_S
                && sig_s > 0.0
                && sig_s * 100.0 >= eval_s * confirm_pct as f64
        };

        self.flush_stale_iq().await;
        self.inner.lock().await.gate.reset();

        loop {
            {
                let inner = self.inner.lock().await;
                if inner.stop {
                    return Ok(());
                }
            }
            let now = Instant::now();
            if chunks >= 2 && eval_chunks >= 2 && now >= deadline {
                if gate_wait <= 0.0 || recent_ok(eval_time_s, signal_time_s) || now >= weak_deadline {
                    break;
                }
            }
            if now >= hard_deadline {
                break;
            }
            let chunk = self.read_chunk().await?;
            if chunk.pcm.is_empty() {
                continue;
            }
            self.emit_spectrum(&chunk).await;
            let snr_chunk;
            {
                let mut inner = self.inner.lock().await;
                while inner.pre.len() >= 30 {
                    inner.pre.pop_front();
                }
                inner.pre.push_back((chunk.ts, chunk.pcm.clone(), chunk.rssi));
                inner.rssi = chunk.rssi;
                if chunk.rssi > peak {
                    peak = chunk.rssi;
                }
                let (s, noise_est) = self.chunk_snr(&inner, &chunk);
                snr_chunk = s;
                if let Some(noise) = noise_est {
                    noise_values.push(noise);
                } else {
                    Self::update_floor(&mut inner, chunk.rssi);
                }
                chunks += 1;
                if noise_gate {
                    let kind = inner.gate.push(&chunk.pcm);
                    let gate_ready = inner.gate.ready;
                    if !gate_ready {
                        continue;
                    }
                    eval_chunks += 1;
                    let block_s = chunk.pcm.len() as f64 / 2.0 / AUDIO_SR as f64;
                    let ok = snr_chunk >= self.profile.read().unwrap().squelch_db && analysis::is_signal(kind);
                    eval_time_s += block_s;
                    if ok {
                        signal_chunks += 1;
                        signal_time_s += block_s;
                        last_signal_at = Some(Instant::now());
                    }
                } else {
                    eval_chunks += 1;
                    let ok = snr_chunk >= self.profile.read().unwrap().squelch_db;
                    if ok {
                        signal_chunks += 1;
                        last_signal_at = Some(Instant::now());
                    }
                }
            }
        }
        let _ = signal_chunks;

        {
            let mut inner = self.inner.lock().await;
            if !noise_values.is_empty() {
                inner.noise_floor = noise_values.iter().sum::<f64>() / noise_values.len() as f64;
                inner.floor_init = true;
            }
            inner.snr = (peak - inner.noise_floor).max(0.0);
        }
        self.emit_state().await;
        if self.is_ignored(freq) {
            return Ok(());
        }
        let profile = self.profile();
        let mut wanted = {
            let inner = self.inner.lock().await;
            inner.snr >= profile.squelch_db
        };
        if wanted && noise_gate {
            wanted = recent_ok(eval_time_s, signal_time_s);
        }
        if wanted && last_signal_at.is_none() {
            last_signal_at = Some(Instant::now());
        }

        let still_ok = {
            let inner = self.inner.lock().await;
            !inner.stop && inner.manual.is_none() && !inner.reload
        };
        if wanted && still_ok {
            let confirm = self.read_chunk().await?;
            if confirm.pcm.is_empty() {
                wanted = false;
            } else {
                let mut inner = self.inner.lock().await;
                if let Some(noise) = confirm.noise_db.filter(|n| n.is_finite()) {
                    let noise = noise.clamp(-130.0, -20.0);
                    inner.noise_floor = inner.noise_floor * 0.88 + noise * 0.12;
                }
                inner.rssi = confirm.rssi;
                if confirm.rssi > peak {
                    peak = confirm.rssi;
                }
                inner.snr = (confirm.rssi - inner.noise_floor).max(0.0);
                let mut ok = inner.snr >= profile.squelch_db;
                if ok && noise_gate {
                    let kind = inner.gate.push(&confirm.pcm);
                    ok = inner.gate.ready && analysis::is_signal(kind);
                }
                if ok {
                    while inner.pre.len() >= 30 {
                        inner.pre.pop_front();
                    }
                    inner.pre.push_back((confirm.ts, confirm.pcm.clone(), confirm.rssi));
                    last_signal_at = Some(Instant::now());
                } else {
                    wanted = false;
                }
                drop(inner);
                self.emit_spectrum(&confirm).await;
                self.emit_state().await;
            }
        }

        let still_ok = {
            let inner = self.inner.lock().await;
            !inner.stop && inner.manual.is_none() && !inner.reload
        };
        if wanted && still_ok {
            self.record(freq, mode, name, peak, last_signal_at).await?;
            return Ok(());
        }
        let still_ok = {
            let inner = self.inner.lock().await;
            !inner.stop && inner.manual.is_none() && !inner.reload
        };
        if let (Some(lsa), true) = (last_signal_at, still_ok) {
            let (restarted, new_peak) = self.wait_hang(peak, lsa, &mode).await?;
            let still_ok = {
                let inner = self.inner.lock().await;
                !inner.stop && inner.manual.is_none() && !inner.reload
            };
            if restarted && still_ok {
                self.record(freq, mode, name, new_peak, Some(Instant::now())).await?;
            }
        }
        Ok(())
    }

    async fn wait_hang(self: &Arc<Self>, mut peak: f64, last_signal_at: Instant, mode: &str) -> Result<(bool, f64), String> {
        let profile = self.profile();
        if profile.hang_ms == 0 {
            return Ok((false, peak));
        }
        let digital = is_digital(mode);
        let mut last_emit = Instant::now();
        loop {
            {
                let inner = self.inner.lock().await;
                if inner.stop || inner.manual.is_some() || inner.reload {
                    break;
                }
            }
            if last_signal_at.elapsed().as_millis() as u64 >= profile.hang_ms {
                break;
            }
            let chunk = self.read_chunk().await?;
            if chunk.pcm.is_empty() {
                continue;
            }
            self.emit_spectrum(&chunk).await;
            let hit;
            {
                let mut inner = self.inner.lock().await;
                while inner.pre.len() >= 30 {
                    inner.pre.pop_front();
                }
                inner.pre.push_back((chunk.ts, chunk.pcm.clone(), chunk.rssi));
                inner.rssi = chunk.rssi;
                if chunk.rssi > peak {
                    peak = chunk.rssi;
                }
                let (snr_chunk, noise_est) = self.chunk_snr(&inner, &chunk);
                if let Some(noise) = noise_est {
                    inner.noise_floor = inner.noise_floor * 0.88 + noise * 0.12;
                } else {
                    Self::update_floor(&mut inner, chunk.rssi);
                }
                inner.snr = snr_chunk.max(0.0);
                let signal = if snr_chunk >= profile.squelch_db {
                    if digital || !config::global().noise_gate() {
                        true
                    } else {
                        let kind = inner.gate.push(&chunk.pcm);
                        analysis::is_signal(kind)
                    }
                } else {
                    false
                };
                hit = signal;
            }
            if last_emit.elapsed() >= Duration::from_millis(200) {
                last_emit = Instant::now();
                self.emit_state().await;
            }
            if hit {
                self.emit_state().await;
                return Ok((true, peak));
            }
        }
        Ok((false, peak))
    }

    // -- recording ----------------------------------------------------------
    async fn record(self: &Arc<Self>, freq: u64, mode: String, name: Option<String>, mut peak: f64, last_signal_at: Option<Instant>) -> Result<(), String> {
        let digital = is_digital(&mode);
        let profile = self.profile();
        let rec_id = new_id();
        let started = Utc::now();
        let path = path_for(&started, &rec_id, freq, name.as_deref());
        let mut wav = match WavWriter::create(&path, AUDIO_SR, 1) {
            Ok(w) => w,
            Err(e) => return Err(format!("cannot create recording file: {e}")),
        };
        let inner_floor = self.inner.lock().await.noise_floor;
        let mut info = RecordingInfo {
            id: rec_id.clone(),
            sdr: self.device.info().id,
            freq,
            mode: mode.clone(),
            name: name.clone(),
            started_at: started,
            ended_at: None,
            duration_ms: 0,
            peak_snr: Some(round1(peak - inner_floor)),
            rssi: Some(round1(peak)),
            codec: config::AUDIO_CODEC.into(),
            sample_rate: AUDIO_SR,
            channels: 1,
            size_bytes: 0,
            path: path.to_string_lossy().to_string(),
            wideband: false,
        };
        // pre-roll
        let pre: Vec<(f64, Vec<u8>, f64)> = {
            let mut inner = self.inner.lock().await;
            let floor = inner.noise_floor;
            let threshold = floor + profile.squelch_db;
            let pre: Vec<_> = inner.pre.iter().cloned().collect();
            let start_idx = pre.iter().position(|(_, _, rssi)| *rssi >= threshold).unwrap_or(0);
            for (_, pcm, _) in &pre[start_idx..] {
                wav.write(pcm);
            }
            inner.snr = (peak - floor).max(0.0);
            pre[start_idx..].to_vec()
        };
        let _ = pre;

        // optimistic candidate
        let candidate_until = Instant::now() + Duration::from_millis(300);
        let mut candidate_total = 0u32;
        let mut candidate_eval = 0u32;
        let mut candidate_signal = 0u32;
        while Instant::now() < candidate_until {
            {
                let inner = self.inner.lock().await;
                if inner.stop || inner.manual.is_some() || inner.reload {
                    break;
                }
            }
            let chunk = self.read_chunk().await?;
            if chunk.pcm.is_empty() {
                continue;
            }
            {
                let mut inner = self.inner.lock().await;
                inner.rssi = chunk.rssi;
                if chunk.rssi > peak {
                    peak = chunk.rssi;
                }
                if let Some(noise) = chunk.noise_db.filter(|n| n.is_finite()) {
                    let noise = noise.clamp(-130.0, -20.0);
                    inner.noise_floor = inner.noise_floor * 0.88 + noise * 0.12;
                }
                inner.snr = (chunk.rssi - inner.noise_floor).max(0.0);
                let mut kind: &str = "voice";
                if config::global().noise_gate() && !digital {
                    kind = inner.gate.push(&chunk.pcm);
                    if inner.gate.ready {
                        candidate_eval += 1;
                    }
                }
                if inner.snr >= profile.squelch_db
                    && (digital || !config::global().noise_gate() || analysis::is_signal(kind))
                {
                    candidate_signal += 1;
                }
            }
            wav.write(&chunk.pcm);
            self.emit_spectrum(&chunk).await;
            candidate_total += 1;
        }
        let _ = candidate_total;
        let accept = if digital {
            candidate_signal >= 1
        } else if config::global().noise_gate() {
            let pct = config::global().record_filter().confirm_percent;
            candidate_signal >= 1 && candidate_signal as i64 * 100 >= (candidate_eval.max(1) as i64) * pct
        } else {
            true
        };
        if !accept {
            wav.close();
            let _ = std::fs::remove_file(&path);
            if let (Some(lsa), true) = (last_signal_at, {
                let inner = self.inner.lock().await;
                !inner.stop && inner.manual.is_none() && !inner.reload
            }) {
                if let Ok((true, np)) = Box::pin(self.wait_hang(peak, lsa, &mode)).await {
                    let ok = {
                        let inner = self.inner.lock().await;
                        !inner.stop && inner.manual.is_none() && !inner.reload
                    };
                    if ok {
                        return Box::pin(self.record(freq, mode, name, np, Some(Instant::now()))).await;
                    }
                }
            }
            return Ok(());
        }
        {
            let inner = self.inner.lock().await;
            info.peak_snr = Some(round1((peak - inner.noise_floor).max(0.0)));
        }
        info.rssi = Some(round1(peak));
        {
            let mut inner = self.inner.lock().await;
            inner.state = "recording".into();
        }
        self.emit_state().await;
        self.hub.publish_json(&json!({"type": "signal_start", "recording": info.public_value()}));

        let mut last_active = Instant::now();
        let mut seq: u64 = 0;
        let mut recent: VecDeque<bool> = VecDeque::with_capacity(16);
        loop {
            {
                let inner = self.inner.lock().await;
                if inner.stop || inner.manual.is_some() || inner.reload {
                    break;
                }
            }
            let chunk = self.read_chunk().await?;
            if chunk.pcm.is_empty() {
                continue;
            }
            {
                let mut inner = self.inner.lock().await;
                inner.rssi = chunk.rssi;
                if let Some(noise) = chunk.noise_db.filter(|n| n.is_finite()) {
                    let noise = noise.clamp(-130.0, -20.0);
                    inner.noise_floor = inner.noise_floor * 0.88 + noise * 0.12;
                }
                inner.snr = chunk.rssi - inner.noise_floor;
                let hold_threshold =
                    (profile.squelch_db - RECORD_HOLD_HYSTERESIS_DB).max(0.0);
                let is_sig = inner.snr >= hold_threshold;
                if recent.len() >= 16 {
                    recent.pop_front();
                }
                recent.push_back(is_sig);
                let pct = config::global().record_filter().confirm_percent;
                let needed = ((recent.len() as i64 * pct) / 100).max(1) as usize;
                let ones = recent.iter().filter(|b| **b).count();
                if is_sig && ones >= needed {
                    last_active = Instant::now();
                }
            }
            wav.write(&chunk.pcm);
            self.hub.publish_audio(
                json!({
                    "type": "audio", "rec_id": rec_id, "seq": seq, "sr": AUDIO_SR, "rssi": round1(chunk.rssi)
                }),
                &chunk.pcm,
            );
            self.emit_spectrum(&chunk).await;
            seq += 1;
            if seq % 5 == 0 {
                self.emit_state().await;
            }
            if last_active.elapsed().as_millis() as u64 >= profile.hang_ms {
                break;
            }
            let max_secs = if profile.max_record_seconds > 0 { profile.max_record_seconds } else { config::global().max_record_seconds };
            if wav.data_bytes as u64 >= max_secs * AUDIO_SR as u64 * 2 {
                break;
            }
        }
        let size = wav.close();
        info.ended_at = Some(Utc::now());
        info.duration_ms = (size / 2 * 1000 / AUDIO_SR as u64) as i64;
        info.size_bytes = size + 44;
        if info.duration_ms < profile.min_signal_ms as i64 {
            let _ = std::fs::remove_file(&path);
            self.hub.publish_json(&json!({"type": "signal_discard", "rec_id": rec_id}));
        } else {
            self.storage.add(&info);
            self.hub.publish_json(&json!({"type": "signal_end", "recording": info.public_value()}));
        }
        {
            let mut inner = self.inner.lock().await;
            inner.state = "scanning".into();
        }
        self.emit_state().await;
        Ok(())
    }

    // -- manual listening ---------------------------------------------------
    async fn listen(self: &Arc<Self>, freq: u64, mode: String) -> Result<(), String> {
        self.device.set_scanning(false);
        self.clear_activity();
        let digital = is_digital(&mode);
        if digital {
            self.ensure_decoder(&mode, true).await;
        }
        let offset_hz = {
            let mut inner = self.inner.lock().await;
            inner.lo_freq = freq;
            inner.current_mode = mode.clone();
            inner.pre.clear();
            self.apply_mode_bandwidth(&mut inner, &mode);
            inner.offset_hz
        };
        self.device.tune(freq, &mode).await?;
        if offset_hz != 0 {
            self.device.set_offset(offset_hz);
        }
        {
            let mut inner = self.inner.lock().await;
            inner.current_freq = (freq as f64 + inner.offset_hz as f64).round() as u64;
            self.freq_cache.store(inner.current_freq, Ordering::Relaxed);
            inner.state = "listening".into();
        }
        self.emit_state().await;
        let _ = self.device.drain().await;
        {
            let mut inner = self.inner.lock().await;
            inner.listen_started_at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
        }

        let mut seq: u64 = 0;
        let mut last_emit = Instant::now();
        let mut result: Result<(), String> = Ok(());
        self.inner.lock().await.listen_active = true;
        loop {
            let (manual, stop) = {
                let inner = self.inner.lock().await;
                (inner.manual.clone(), inner.stop)
            };
            if stop || manual != Some((freq, mode.clone())) {
                break;
            }
            let chunk = match self.read_chunk().await {
                Ok(c) => c,
                Err(e) => {
                    result = Err(e);
                    break;
                }
            };
            if chunk.pcm.is_empty() {
                continue;
            }
            let audio_id;
            let mut manual_limit_hit = false;
            {
                let mut inner = self.inner.lock().await;
                inner.rssi = chunk.rssi;
                if let Some(noise) = chunk.noise_db.filter(|n| n.is_finite()) {
                    let noise = noise.clamp(-130.0, -20.0);
                    if !inner.floor_init {
                        inner.noise_floor = noise;
                        inner.floor_init = true;
                    } else {
                        inner.noise_floor = inner.noise_floor * 0.88 + noise * 0.12;
                    }
                    inner.snr = (chunk.rssi - inner.noise_floor).max(0.0);
                } else {
                    Self::update_floor(&mut inner, chunk.rssi);
                    inner.snr = chunk.rssi - inner.noise_floor;
                }
                audio_id = if inner.manual_record {
                    inner.manual_info.as_ref().map(|i| i.id.clone()).unwrap_or_else(|| "live".into())
                } else {
                    "live".into()
                };
                if inner.manual_record {
                    if let Some(wav) = inner.manual_wav.as_mut() {
                        wav.write(&chunk.pcm);
                    }
                    inner.manual_bytes += chunk.pcm.len() as u64;
                    let profile = self.profile.read().unwrap();
                    let max_secs = if profile.max_record_seconds > 0 { profile.max_record_seconds } else { config::global().max_record_seconds };
                    if inner.manual_bytes >= max_secs * AUDIO_SR as u64 * 2 {
                        manual_limit_hit = true;
                    }
                }
                let _ = digital;
            }
            self.hub.publish_audio(
                json!({"type": "audio", "rec_id": audio_id, "seq": seq, "sr": AUDIO_SR, "rssi": round1(chunk.rssi)}),
                &chunk.pcm,
            );
            self.emit_spectrum(&chunk).await;
            seq += 1;
            if manual_limit_hit {
                self.set_manual_record(false).await;
            }
            if last_emit.elapsed() >= Duration::from_millis(500) {
                last_emit = Instant::now();
                self.emit_state().await;
            }
        }
        let had_record = {
            let mut inner = self.inner.lock().await;
            let had = inner.manual_record;
            if had {
                inner.manual_record = false;
            }
            had
        };
        if had_record {
            self.close_manual_record().await;
        }
        let mut inner = self.inner.lock().await;
        inner.listen_active = false;
        drop(inner);
        result
    }

    async fn idle_waterfall(self: &Arc<Self>) {
        self.device.set_scanning(false);
        self.clear_activity();
        let mut last_state = Instant::now();
        loop {
            {
                let inner = self.inner.lock().await;
                if inner.stop || !inner.scan_paused || inner.manual.is_some() {
                    break;
                }
            }
            let chunk = match tokio::time::timeout(Duration::from_millis(500), self.read_chunk()).await {
                Ok(Ok(c)) => c,
                Ok(Err(_)) => break,
                Err(_) => continue,
            };
            let has_spec = chunk.spectrum.as_ref().map(|s| !s.is_empty()).unwrap_or(false);
            if !has_spec && chunk.pcm.is_empty() {
                continue;
            }
            self.emit_spectrum(&chunk).await;
            if last_state.elapsed() >= Duration::from_millis(500) {
                self.inner.lock().await.rssi = chunk.rssi;
                self.emit_state().await;
                last_state = Instant::now();
            }
            tokio::task::yield_now().await;
        }
    }

    async fn idle_keepalive(self: &Arc<Self>) {
        self.device.set_scanning(false);
        self.clear_activity();
        let deadline = Instant::now() + Duration::from_millis(500);
        let mut consumed = false;
        while Instant::now() < deadline {
            {
                let inner = self.inner.lock().await;
                if inner.stop || inner.manual.is_some() || inner.reload {
                    break;
                }
            }
            if !self.build_plan().await.is_empty() || !self.build_band_search_tiles().await.is_empty() {
                break;
            }
            let recording = !self.inner.lock().await.iq_recorders.is_empty();
            if recording {
                // Keep draining chunks into the IQ recorder instead of skipping.
                match tokio::time::timeout(Duration::from_millis(200), self.read_chunk()).await {
                    Ok(Ok(_)) => consumed = true,
                    _ => break,
                }
            } else {
                match tokio::time::timeout(Duration::from_millis(200), self.device.skip()).await {
                    Ok(Ok(())) => consumed = true,
                    _ => break,
                }
            }
        }
        if !consumed {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    }
}

fn result_err_str(last: String) -> Option<String> {
    if last.is_empty() { None } else { Some(last) }
}

pub(crate) fn path_for(started: &DateTime<Utc>, rec_id: &str, freq: u64, name: Option<&str>) -> PathBuf {
    let local = started.with_timezone(&Local);
    let stamp = format!(
        "{:04}-{:02}-{:02}_{:02}-{:02}-{:02}",
        local.year(), local.month(), local.day(), local.hour(), local.minute(), local.second()
    );
    let raw_label = name.unwrap_or("").trim();
    let mut label = String::new();
    let mut prev_us = false;
    for ch in raw_label.chars() {
        if ch.is_alphanumeric() || ch == '_' || ch == '-' {
            label.push(ch);
            prev_us = false;
        } else if !prev_us {
            label.push('_');
            prev_us = true;
        }
    }
    let label = label.trim_matches('_').chars().take(40).collect::<String>();
    let label = if label.is_empty() { format!("{:.4}MHz", freq as f64 / 1e6) } else { label };
    let dir = config::global().audio_dir.join(format!("{:04}", local.year())).join(format!("{:02}", local.month())).join(format!("{:02}", local.day()));
    let path = dir.join(format!("{stamp}_{label}.wav"));
    if path.exists() {
        dir.join(format!("{stamp}_{label}_{}.wav", &rec_id[..rec_id.len().min(6)]))
    } else {
        path
    }
}

// -- JSON helpers -----------------------------------------------------------
pub fn value_to_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

pub fn json_u64(v: &Value) -> Option<u64> {
    match v {
        Value::Number(n) => n.as_u64().or_else(|| n.as_f64().filter(|f| *f >= 0.0).map(|f| f as u64)),
        Value::String(s) => s.trim().parse::<u64>().ok().or_else(|| s.trim().parse::<f64>().ok().filter(|f| *f >= 0.0).map(|f| f as u64)),
        Value::Bool(b) => Some(*b as u64),
        _ => None,
    }
}

pub fn json_f64(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().replace(',', ".").parse::<f64>().ok(),
        Value::Bool(b) => Some(*b as u8 as f64),
        _ => None,
    }
}

pub fn json_bool(v: &Value) -> bool {
    match v {
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Value::String(s) => !matches!(s.trim().to_lowercase().as_str(), "" | "0" | "false" | "no" | "off"),
        _ => false,
    }
}

// Keep imports used
#[allow(dead_code)]
fn _unused(_: &StdMutex<()>, _: &dyn Fn(&mut rand::rngs::ThreadRng) -> f64) {
    let _ = compact_json(&json!({}));
    let _ = rand::thread_rng().gen::<f64>();
    let _ = Instant::now();
    let _ = result_err_str(String::new());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(freq: u64, name: &str) -> ScanItem {
        (freq, "nfm".to_string(), Some(name.to_string()))
    }

    #[test]
    fn allocate_scan_shards_matches_python() {
        let r1: Vec<ScanItem> = (0..10)
            .map(|i| item(100_000_000 + i * 125_000, "FM"))
            .collect();
        let r2: Vec<ScanItem> = (0..4)
            .map(|i| item(433_000_000 + i * 25_000, "PMR"))
            .collect();
        let fg: Vec<Vec<ScanItem>> = (0..8)
            .map(|i| vec![item(112_300_000 + i * 1_000_000, &format!("f{i}"))])
            .collect();

        // One range -> one dongle, free dongles split the frequencies.
        let shards = allocate_scan_shards(vec![r1.clone()], fg.clone(), 3);
        assert_eq!(shards[0], r1);
        assert!(!shards[1].iter().chain(shards[2].iter()).any(|i| r1.contains(i)));
        assert_eq!(shards[1].len(), 4);
        assert_eq!(shards[2].len(), 4);
        assert_eq!(shards[1].len() + shards[2].len(), 8);

        // Two ranges -> each dedicated dongle; only the third free dongle
        // receives all discrete frequencies.
        let shards = allocate_scan_shards(vec![r1.clone(), r2.clone()], fg.clone(), 3);
        assert_eq!(shards[0], r1);
        assert_eq!(shards[1], r2);
        assert_eq!(shards[2].len(), 8);

        // One range alone -> only one dongle works.
        let shards = allocate_scan_shards(vec![r1.clone()], Vec::new(), 3);
        assert_eq!(shards[0], r1);
        assert!(shards[1].is_empty());
        assert!(shards[2].is_empty());

        // Only frequencies -> distributed among all scanner dongles.
        let shards = allocate_scan_shards(Vec::new(), fg.clone(), 3);
        let lens: Vec<usize> = shards.iter().map(|s| s.len()).collect();
        assert_eq!(lens, vec![3, 3, 2]);

        // More ranges than dongles -> balanced, frequencies still not lost.
        let shards = allocate_scan_shards(vec![r1.clone(), r2.clone(), r1.clone()], fg.clone(), 2);
        assert_eq!(
            shards[0].len() + shards[1].len(),
            r1.len() + r2.len() + r1.len() + 8
        );
    }

    #[test]
    fn panorama_interval_pacing() {
        assert!((Engine::panorama_interval_for("auto") - 0.066).abs() < 1e-3);
        assert!((Engine::panorama_interval_for("") - 0.066).abs() < 1e-3);
        assert!((Engine::panorama_interval_for("15") - (1.0 / 15.0 - 0.004)).abs() < 1e-3);
        assert!((Engine::panorama_interval_for("30") - (1.0 / 30.0 - 0.004)).abs() < 1e-3);
        // Out-of-range values are clamped.
        assert_eq!(Engine::panorama_interval_for("2"), 0.25);
    }

    // -- live IQ recording ---------------------------------------------------
    struct FakeIqDevice {
        driver: String,
        multi: bool,
        capable: bool,
        rate: u32,
        iq_enabled: Arc<AtomicBool>,
        set_calls: Arc<StdMutex<Vec<bool>>>,
        chunks: Arc<StdMutex<VecDeque<AudioChunk>>>,
    }

    #[async_trait::async_trait]
    impl SdrDevice for FakeIqDevice {
        fn info(&self) -> crate::models::SdrInfo {
            crate::models::SdrInfo {
                id: "fake".into(),
                name: "Fake".into(),
                driver: self.driver.clone(),
                min_freq: 0,
                max_freq: 0,
                sample_rate: self.rate as u64,
                connected: true,
                tuner: String::new(),
                max_sample_rate: 2_400_000,
                gain_db: None,
            }
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, _freq: u64, _mode: &str) -> Result<(), String> {
            Ok(())
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            Ok(self
                .chunks
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .pop_front()
                .unwrap_or_default())
        }
        fn sample_rate(&self) -> u32 {
            self.rate
        }
        fn set_iq_recording_enabled(&self, enabled: bool) {
            self.iq_enabled.store(enabled, Ordering::SeqCst);
            self.set_calls
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .push(enabled);
        }
        fn is_multi(&self) -> bool {
            self.multi
        }
        fn iq_capable(&self) -> bool {
            self.capable
        }
    }

    fn ensure_iq_test_config() -> Arc<config::Config> {
        static CFG_LOCK: StdMutex<()> = StdMutex::new(());
        let _g = CFG_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        if !config::is_initialized() {
            let dir = std::env::temp_dir().join(format!(
                "sdrscan-rust-scan-iq-cfg-{}",
                std::process::id()
            ));
            let _ = std::fs::create_dir_all(&dir);
            std::env::set_var("SDRSCAN_HOME", &dir);
        }
        config::Config::init()
    }

    fn make_iq_engine(
        dev: Arc<dyn SdrDevice>,
        tag: &str,
    ) -> (Arc<Engine>, Arc<Storage>, PathBuf) {
        ensure_iq_test_config();
        let tmp = std::env::temp_dir().join(format!(
            "sdrscan-rust-scan-iq-{}-{}",
            std::process::id(),
            tag
        ));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(&tmp).unwrap();
        let storage = Arc::new(
            Storage::open(&tmp.join("test.sqlite3"), &tmp.join("audio")).unwrap(),
        );
        let hub = Arc::new(Hub::new());
        let engine = Engine::new(dev, storage.clone(), hub);
        (engine, storage, tmp)
    }

    fn fake_iq_device(
        driver: &str,
        multi: bool,
        capable: bool,
    ) -> (
        Arc<FakeIqDevice>,
        Arc<AtomicBool>,
        Arc<StdMutex<Vec<bool>>>,
        Arc<StdMutex<VecDeque<AudioChunk>>>,
    ) {
        let iq_enabled = Arc::new(AtomicBool::new(false));
        let set_calls = Arc::new(StdMutex::new(Vec::new()));
        let chunks = Arc::new(StdMutex::new(VecDeque::new()));
        let dev = Arc::new(FakeIqDevice {
            driver: driver.into(),
            multi,
            capable,
            rate: 240_000,
            iq_enabled: iq_enabled.clone(),
            set_calls: set_calls.clone(),
            chunks: chunks.clone(),
        });
        (dev, iq_enabled, set_calls, chunks)
    }

    #[tokio::test]
    async fn iq_recording_rejects_non_capable_devices() {
        let _cfg = ensure_iq_test_config();
        let expected = "Немає підключеного приймача, який підтримує запис IQ (не mock)";
        // single mock receiver
        let (dev, enabled, calls, _chunks) = fake_iq_device("mock", false, false);
        let (engine, _storage, tmp) = make_iq_engine(dev, "mock");
        let err = engine.start_iq_recording(None).await.unwrap_err();
        assert_eq!(err.status_code(), 400);
        assert_eq!(err.detail(), expected);
        assert!(!enabled.load(Ordering::SeqCst));
        assert!(calls.lock().unwrap().is_empty());
        assert_eq!(
            engine.iq_recording_status().await,
            json!({"active": false, "recording": null, "recordings": []})
        );
        assert!(engine.stop_iq_recording().await.is_none());
        assert_eq!(engine.stop_iq_recording().await, None);
        let _ = std::fs::remove_dir_all(&tmp);

        // multi receiver without a capable panorama slot
        let (dev, enabled, calls, _chunks) = fake_iq_device("multi", true, false);
        let (engine, _storage, tmp) = make_iq_engine(dev, "multi_bad");
        let err = engine.start_iq_recording(Some(5.0)).await.unwrap_err();
        assert_eq!(err.status_code(), 400);
        assert_eq!(err.detail(), expected);
        assert!(!enabled.load(Ordering::SeqCst));
        assert!(calls.lock().unwrap().is_empty());
        let _ = std::fs::remove_dir_all(&tmp);

        // multi receiver with a capable single panorama slot is accepted
        let cfg = ensure_iq_test_config();
        let (dev, enabled, calls, _chunks) = fake_iq_device("multi", true, true);
        let (engine, _storage, tmp) = make_iq_engine(dev, "multi_ok");
        let info = engine.start_iq_recording(Some(0.0)).await.unwrap();
        assert_eq!(info["active"], json!(true));
        let rec_file = info["recording"]["file"].as_str().unwrap().to_string();
        assert_eq!(info["recording"]["format"], json!("cu8"));
        // seconds <= 0 keeps the 300 s default safety cap
        let remaining = info["remaining_s"].as_f64().unwrap();
        assert!(remaining > 299.0 && remaining <= 300.0, "remaining={remaining}");
        assert_eq!(*calls.lock().unwrap(), vec![true]);
        assert!(enabled.load(Ordering::SeqCst));
        // No chunks written -> nothing usable, so stop() returns None and the
        // device conversion flag is still switched off (Python behaviour).
        assert!(engine.stop_iq_recording().await.is_none());
        assert_eq!(*calls.lock().unwrap(), vec![true, false]);
        assert!(!enabled.load(Ordering::SeqCst));
        assert_eq!(
            engine.iq_recording_status().await,
            json!({"active": false, "recording": null, "recordings": []})
        );
        let dir = cfg.iq_recordings_dir();
        assert!(!dir.join(&rec_file).exists());
        assert!(!dir.join(format!("{}.json", rec_file.trim_end_matches(".cu8"))).exists());
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn iq_recording_lifecycle_autostop_and_engine_stop() {
        let cfg = ensure_iq_test_config();
        let (dev, enabled, calls, chunks) = fake_iq_device("rtltcp", false, true);
        let (engine, _storage, tmp) = make_iq_engine(dev.clone(), "rtltcp");
        let dir = cfg.iq_recordings_dir();

        // seconds above the ceiling clamp to 3600
        let info = engine.start_iq_recording(Some(99_999.0)).await.unwrap();
        assert_eq!(info["active"], json!(true));
        let remaining = info["remaining_s"].as_f64().unwrap();
        assert!(remaining > 3599.0 && remaining <= 3600.0, "remaining={remaining}");
        let file_name = info["recording"]["file"].as_str().unwrap().to_string();
        let rec_id = info["recording"]["id"].as_str().unwrap().to_string();
        assert_eq!(info["recording"]["mode"], json!("nfm"));
        assert_eq!(info["recording"]["sample_rate"], json!(240_000.0));
        assert_eq!(info["recording"]["format"], json!("cu8"));
        assert_eq!(info["recording"]["fft"], json!(1024));
        assert_eq!(*calls.lock().unwrap(), vec![true]);
        assert!(enabled.load(Ordering::SeqCst));

        // starting again while active just returns the status
        let again = engine.start_iq_recording(Some(1.0)).await.unwrap();
        assert_eq!(again["active"], json!(true));
        assert_eq!(again["recording"]["file"], json!(file_name));
        assert_eq!(*calls.lock().unwrap(), vec![true]);

        // incoming chunks are written through read_chunk (even if pcm is empty)
        for k in 0..2 {
            let mut raw = vec![0u8; 1000];
            raw[0] = k as u8;
            raw[999] = 0xAB;
            chunks.lock().unwrap().push_back(AudioChunk {
                iq_cu8: Some(raw),
                ..Default::default()
            });
            let _ = engine.read_chunk().await.unwrap();
        }
        // chunk without iq_cu8 is ignored for the file
        chunks.lock().unwrap().push_back(AudioChunk::default());
        let _ = engine.read_chunk().await.unwrap();
        // Disk writing runs on a dedicated writer thread; let it flush.
        tokio::time::sleep(Duration::from_millis(60)).await;

        let path = dir.join(&file_name);
        assert_eq!(std::fs::metadata(&path).unwrap().len(), 2000);
        let st = engine.iq_recording_status().await;
        assert_eq!(st["active"], json!(true));
        assert_eq!(st["recording"]["samples"], json!(1000));
        assert_eq!(st["recording"]["size_bytes"], json!(2000));
        assert!(st.get("error").is_none());

        // manual stop saves metadata + sidecar and disables device conversion
        let meta = engine.stop_iq_recording().await.expect("saved metadata");
        assert_eq!(meta["name"], json!(file_name));
        assert_eq!(meta["id"], json!(rec_id));
        assert_eq!(meta["samples"], json!(1000));
        assert_eq!(meta["size_bytes"], json!(2000));
        assert!((meta["duration_s"].as_f64().unwrap() - 1000.0 / 240_000.0).abs() < 1e-12);
        assert_eq!(*calls.lock().unwrap(), vec![true, false]);
        assert!(!enabled.load(Ordering::SeqCst));
        assert_eq!(
            engine.iq_recording_status().await,
            json!({"active": false, "recording": null, "recordings": []})
        );
        let sidecar = dir.join(format!("{rec_id}.json"));
        assert!(sidecar.is_file());
        assert!(path.is_file());
        // Python stop_iq_recording() forwards enabled=false even without a recorder
        assert!(engine.stop_iq_recording().await.is_none());
        assert_eq!(*calls.lock().unwrap(), vec![true, false, false]);

        // auto-stop once the requested seconds have elapsed
        let info = engine.start_iq_recording(Some(0.02)).await.unwrap();
        let file2 = info["recording"]["file"].as_str().unwrap().to_string();
        assert_ne!(file2, file_name);
        assert_eq!(*calls.lock().unwrap(), vec![true, false, false, true]);
        tokio::time::sleep(Duration::from_millis(35)).await;
        chunks.lock().unwrap().push_back(AudioChunk {
            iq_cu8: Some(vec![1u8; 64]),
            ..Default::default()
        });
        let _ = engine.read_chunk().await.unwrap();
        tokio::time::sleep(Duration::from_millis(40)).await;
        assert_eq!(
            engine.iq_recording_status().await,
            json!({"active": false, "recording": null, "recordings": []})
        );
        assert_eq!(*calls.lock().unwrap(), vec![true, false, false, true, false]);
        let p2 = dir.join(&file2);
        assert_eq!(std::fs::metadata(&p2).unwrap().len(), 64);
        let s2 = dir.join(format!("{}.json", file2.trim_end_matches(".cu8")));
        assert!(s2.is_file());
        let saved2: Value = serde_json::from_str(&std::fs::read_to_string(&s2).unwrap()).unwrap();
        assert_eq!(saved2["samples"], json!(32));
        assert_eq!(saved2["size_bytes"], json!(64));

        // Engine::stop also stops and saves an active IQ recording
        let info = engine.start_iq_recording(None).await.unwrap();
        let file3 = info["recording"]["file"].as_str().unwrap().to_string();
        assert_eq!(*calls.lock().unwrap(), vec![true, false, false, true, false, true]);
        engine.stop().await;
        assert_eq!(
            engine.iq_recording_status().await,
            json!({"active": false, "recording": null, "recordings": []})
        );
        assert_eq!(
            *calls.lock().unwrap(),
            vec![true, false, false, true, false, true, false]
        );
        let p3 = dir.join(&file3);
        let s3 = dir.join(format!("{}.json", file3.trim_end_matches(".cu8")));
        // no chunks were written in this session -> discarded (no metadata)
        assert!(!p3.exists());
        assert!(!s3.exists());

        // cleanup files from earlier sessions
        let _ = std::fs::remove_file(&path);
        let _ = std::fs::remove_file(&sidecar);
        let _ = std::fs::remove_file(&p2);
        let _ = std::fs::remove_file(&s2);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    // -- DSD-FME decoder integration ----------------------------------------
    struct TuneFakeDevice {
        rate: u32,
        min_freq: u64,
        max_freq: u64,
        offset_ok: AtomicBool,
        tune_ok: AtomicBool,
        calls: StdMutex<Vec<String>>,
    }

    #[async_trait::async_trait]
    impl SdrDevice for TuneFakeDevice {
        fn info(&self) -> crate::models::SdrInfo {
            crate::models::SdrInfo {
                id: "tunefake".into(),
                name: "TuneFake".into(),
                driver: "mock".into(),
                min_freq: self.min_freq,
                max_freq: self.max_freq,
                sample_rate: self.rate as u64,
                connected: true,
                tuner: String::new(),
                max_sample_rate: 2_400_000,
                gain_db: None,
            }
        }
        async fn open(&self) -> Result<(), String> {
            Ok(())
        }
        async fn close(&self) -> Result<(), String> {
            Ok(())
        }
        async fn tune(&self, freq: u64, mode: &str) -> Result<(), String> {
            self.calls
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .push(format!("tune:{freq}:{mode}"));
            if self.tune_ok.load(Ordering::SeqCst) {
                Ok(())
            } else {
                Err("tune failed".into())
            }
        }
        async fn read(&self) -> Result<AudioChunk, String> {
            Ok(AudioChunk::default())
        }
        fn sample_rate(&self) -> u32 {
            self.rate
        }
        fn set_offset(&self, hz: i64) -> bool {
            self.calls
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .push(format!("offset:{hz}"));
            self.offset_ok.load(Ordering::SeqCst)
        }
    }

    fn make_tune_engine(tag: &str) -> (Arc<Engine>, Arc<TuneFakeDevice>, PathBuf) {
        ensure_iq_test_config();
        let tmp = std::env::temp_dir().join(format!(
            "sdrscan-rust-scan-dsd-{}-{}",
            std::process::id(),
            tag
        ));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(&tmp).unwrap();
        let storage = Arc::new(
            Storage::open(&tmp.join("test.sqlite3"), &tmp.join("audio")).unwrap(),
        );
        let dev = Arc::new(TuneFakeDevice {
            rate: 2_400_000,
            min_freq: 24_000_000,
            max_freq: 1_766_000_000,
            offset_ok: AtomicBool::new(true),
            tune_ok: AtomicBool::new(true),
            calls: StdMutex::new(Vec::new()),
        });
        let engine = Engine::new(dev.clone(), storage, Arc::new(Hub::new()));
        (engine, dev, tmp)
    }

    #[tokio::test]
    async fn decoder_snapshot_has_default_shape_and_availability() {
        let (engine, dev, tmp) = make_tune_engine("snap");
        let snap = engine.snapshot().await;
        let dec = &snap["decoder"];
        assert_eq!(dec["available"], json!(find_dsd_fme().is_some()));
        assert_eq!(dec["running"], json!(false));
        assert_eq!(dec["mode"], json!(""));
        assert_eq!(dec["trunking"], json!(false));
        for key in ["sync", "tg", "src", "nac", "ran", "cc", "slot"] {
            assert!(dec.get(key).is_some(), "missing decoder.{key}");
        }
        assert_eq!(dec["sync"], json!(false));
        assert!(dec["tg"].is_null() && dec["src"].is_null() && dec["nac"].is_null());
        assert_eq!(dev.calls.lock().unwrap().len(), 0);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn decoder_tune_validates_and_moves_vfo() {
        let (engine, dev, tmp) = make_tune_engine("tune");
        let lo = 433_000_000u64;
        let calls = || dev.calls.lock().unwrap().clone();

        // Not in manual listening -> rejected.
        assert!(!engine.decoder_tune(433_500_000).await);
        assert!(calls().is_empty());

        {
            let mut inner = engine.inner.lock().await;
            inner.manual = Some((lo, "dmr".into()));
            inner.current_mode = "dmr".into();
            inner.lo_freq = lo;
            inner.current_freq = lo;
            inner.listen_active = false;
        }
        // Listen loop not active -> rejected.
        assert!(!engine.decoder_tune(433_500_000).await);

        engine.inner.lock().await.listen_active = true;
        // Range guards: 100 kHz..9 GHz, then the device's own min/max.
        for bad in [99_999, 9_000_000_001, 20_000_000, 1_800_000_000] {
            assert!(!engine.decoder_tune(bad).await, "bad freq {bad} accepted");
        }
        // Analog manual mode -> rejected.
        engine.inner.lock().await.manual = Some((lo, "nfm".into()));
        assert!(!engine.decoder_tune(433_500_000).await);
        assert!(calls().is_empty());
        engine.inner.lock().await.manual = Some((lo, "dmr".into()));

        // Inside the half-span (limit = 2.4 MS/s * 0.47 = 1.128 MHz): software VFO shift.
        assert!(engine.decoder_tune(433_500_000).await);
        assert_eq!(calls(), vec!["offset:500000"]);
        {
            let inner = engine.inner.lock().await;
            assert_eq!(inner.offset_hz, 500_000);
            assert_eq!(inner.current_freq, 433_500_000);
            assert_eq!(inner.lo_freq, lo);
            assert_eq!(engine.freq_cache.load(Ordering::Relaxed), 433_500_000);
            assert_eq!(inner.manual, Some((lo, "dmr".into())));
        }
        assert_eq!(engine.snapshot().await["freq"], json!(433_500_000));

        // Outside the span: retune the device, reset the offset and LO.
        dev.calls.lock().unwrap().clear();
        assert!(engine.decoder_tune(434_500_000).await);
        assert_eq!(calls(), vec!["tune:434500000:dmr", "offset:0"]);
        {
            let inner = engine.inner.lock().await;
            assert_eq!(inner.offset_hz, 0);
            assert_eq!(inner.current_freq, 434_500_000);
            assert_eq!(inner.lo_freq, 434_500_000);
            assert_eq!(inner.manual, Some((lo, "dmr".into())));
        }

        // set_offset failure: within span, nothing changes.
        dev.calls.lock().unwrap().clear();
        {
            let mut inner = engine.inner.lock().await;
            inner.lo_freq = lo;
            inner.offset_hz = 0;
            inner.current_freq = lo;
        }
        dev.offset_ok.store(false, Ordering::SeqCst);
        assert!(!engine.decoder_tune(433_500_000).await);
        assert_eq!(calls(), vec!["offset:500000"]);
        assert_eq!(engine.inner.lock().await.current_freq, lo);
        dev.offset_ok.store(true, Ordering::SeqCst);

        // Device tune failure: returns false and leaves VFO state untouched.
        dev.calls.lock().unwrap().clear();
        dev.tune_ok.store(false, Ordering::SeqCst);
        assert!(!engine.decoder_tune(434_500_000).await);
        assert_eq!(calls(), vec!["tune:434500000:dmr"]);
        {
            let inner = engine.inner.lock().await;
            assert_eq!(inner.current_freq, lo);
            assert_eq!(inner.lo_freq, lo);
            assert_eq!(inner.offset_hz, 0);
        }
        dev.tune_ok.store(true, Ordering::SeqCst);

        // Inactive listen flag wins again after leaving listening.
        engine.inner.lock().await.listen_active = false;
        assert!(!engine.decoder_tune(433_500_000).await);
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn read_chunk_digital_path_uses_real_decoder_when_available() {
        ensure_iq_test_config();
        if find_dsd_fme().is_none() {
            eprintln!("[scan test] dsd-fme.exe not found; skipping digital read_chunk test");
            return;
        }
        let (dev, _enabled, _calls, chunks) = fake_iq_device("mock", false, false);
        let (engine, _storage, tmp) = make_iq_engine(dev, "dsd");
        let digital = vec![0u8; 4800]; // 50 ms of 48 kHz discriminator PCM16LE
        chunks.lock().unwrap().push_back(AudioChunk {
            digital_pcm: Some(digital.clone()),
            digital_mode: Some("dmr".into()),
            rssi: -40.0,
            ..Default::default()
        });
        let chunk = engine.read_chunk().await.unwrap();
        assert!(chunk.digital_pcm.is_none());
        assert!(chunk.digital_mode.is_none());
        let expected = (digital.len() / 3) - ((digital.len() / 3) % 2);
        assert_eq!(chunk.pcm.len(), expected);
        assert!(chunk.pcm.iter().all(|b| *b == 0), "silent decoder pads zeros");
        let decoder = {
            let inner = engine.inner.lock().await;
            assert_eq!(inner.decoder_key, Some(("dmr".into(), false)));
            assert_eq!(inner.decoder_warned.len(), 0);
            inner.decoder.clone().expect("decoder started lazily")
        };
        assert!(decoder.alive());
        let snap = engine.snapshot().await;
        assert_eq!(snap["decoder"]["available"], json!(true));
        assert_eq!(snap["decoder"]["running"], json!(true));
        assert_eq!(snap["decoder"]["mode"], json!("dmr"));
        assert_eq!(snap["decoder"]["trunking"], json!(false));
        assert_eq!(snap["decoder"]["sync"], json!(false));

        engine.stop_decoder().await;
        assert!(!decoder.alive());
        let snap = engine.snapshot().await;
        assert_eq!(snap["decoder"]["running"], json!(false));
        assert_eq!(snap["decoder"]["available"], json!(true));
        engine.stop().await;
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn legacy_channel_exposes_scan_tile_and_clears_it() {
        let (engine, _dev, tmp) = make_tune_engine("tile");
        let idle = engine.snapshot().await;
        assert!(idle.get("scan_tile").is_some(), "scan_tile field must always exist");
        assert!(idle.get("active_channels").is_some(), "active_channels field must always exist");
        assert_eq!(idle["scan_tile"], Value::Null);
        assert_eq!(idle["active_channels"], json!([]));
        *engine.profile.write().unwrap() = ScanProfile {
            settle_ms: 0,
            measure_ms: 250,
            ..ScanProfile::default()
        };
        let eng = engine.clone();
        let freq = 145_500_000u64;
        let task = tokio::spawn(async move {
            eng.channel(freq, "wfm".into(), Some("LegacyEntry".into())).await
        });
        let mut tile_seen: Option<Value> = None;
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline && tile_seen.is_none() {
            let snap = engine.snapshot().await;
            if let Some(tile) = snap["scan_tile"].as_object() {
                tile_seen = Some(Value::Object(tile.clone()));
            }
            tokio::time::sleep(Duration::from_millis(3)).await;
        }
        let tile = tile_seen.expect("scan_tile not set while legacy channel() was measuring");
        assert_eq!(tile["center_hz"], json!(freq));
        assert_eq!(tile["span_hz"], json!(2_400_000.0));
        // wfm channel bandwidth is 200 kHz -> center +/- 100 kHz.
        assert_eq!(tile["low_hz"], json!(145_400_000.0));
        assert_eq!(tile["high_hz"], json!(145_600_000.0));
        assert_eq!(tile["band_search"], json!(false));
        assert_eq!(tile["entry_freq"], json!(freq));
        assert_eq!(tile["name"], json!("LegacyEntry"));
        assert_eq!(tile["mode"], json!("wfm"));
        let joined = tokio::time::timeout(Duration::from_secs(5), task)
            .await
            .expect("legacy channel timed out")
            .expect("join failed");
        joined.unwrap();
        let snap = engine.snapshot().await;
        assert_eq!(snap["scan_tile"], Value::Null, "scan_tile must clear after channel()");
        assert_eq!(snap["active_channels"], json!([]));
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
